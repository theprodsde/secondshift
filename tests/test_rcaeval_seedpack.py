"""RCAEval adapter + postmortem seed pack tests.

Fixtures under tests/fixtures/rcaeval are small synthetic cases in the
exact RCAEval layout (metrics.json + inject_time.txt) — the real
90-case RE2-OB data is downloaded, never committed. The seed-pack
tests run against the real committed pack.
"""

from __future__ import annotations

import unittest
from pathlib import Path

from secondshift.agents import TriageAgent
from secondshift.gate import verify_candidates
from secondshift.memory import InMemoryStore
from secondshift.models import Environment, GateOutcome, Incident, RunMetrics
from secondshift.rcaeval import (
    classify_fault,
    evaluate,
    evaluate_by_suite,
    investigate,
    load_cases,
    parse_label,
    series_signals,
    service_scores,
)
from secondshift.seedpack import load_seedpack, seed_store

FIXTURES = Path(__file__).parent / "fixtures" / "rcaeval"
SEEDPACK = Path(__file__).parent.parent / "data" / "seedpack" / "postmortems.json"


class TestRcaEvalAdapter(unittest.TestCase):
    def setUp(self) -> None:
        self.cases = load_cases(FIXTURES)

    def test_fixture_cases_localize_service_and_fault(self) -> None:
        self.assertEqual(len(self.cases), 3)
        for case in self.cases:
            pred = investigate(case.incident)
            self.assertEqual(pred.service, case.label.service, case.name)
            self.assertEqual(pred.fault, case.label.fault, case.name)
            self.assertTrue(pred.evidence)

    def test_evaluate_report_counts(self) -> None:
        report = evaluate(self.cases)
        self.assertEqual(report.cases, 3)
        self.assertEqual(report.service_top1, 3)
        self.assertEqual(report.joint_top1, 3)
        self.assertIn("3/3", report.format())

    def test_investigator_is_label_blind(self) -> None:
        """Renaming the case (changing the label) cannot change the call."""
        case = self.cases[0]
        baseline = investigate(case.incident)
        import dataclasses

        relabeled = dataclasses.replace(
            case.incident, id="re2ob_emailservice_socket_9"
        )  # different label entirely
        pred = investigate(relabeled)
        self.assertEqual(pred.service, baseline.service)
        self.assertEqual(pred.fault, baseline.fault)
        # And the incident handed over carries no ground truth at all.
        self.assertEqual(case.incident.root_cause, "")
        self.assertEqual(case.incident.verified_fix, "")

    def test_latency_propagation_does_not_indict_caller(self) -> None:
        """Frontend latency is loud in every fixture; root still wins."""
        for case in self.cases:
            self.assertNotEqual(investigate(case.incident).service, "frontend")

    def test_series_signals_z_and_rel(self) -> None:
        columns = {
            "time": [0, 1, 2, 3, 4, 5],
            "svc_cpu": [2.0, 2.0, 2.0, 16.0, 16.0, 16.0],
            "svc_diskio": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
        }
        signals = series_signals(columns, inject_time=3)
        self.assertGreater(signals["svc_cpu_z"], 10)
        self.assertAlmostEqual(signals["svc_cpu_rel"], 7.0)
        self.assertEqual(signals["svc_diskio_z"], 0.0)  # scale floor, no blowup

    def test_series_signals_requires_straddling_window(self) -> None:
        with self.assertRaises(ValueError):
            series_signals({"time": [0, 1], "a_cpu": [1.0, 1.0]}, inject_time=99)

    def test_parse_label_rejects_garbage(self) -> None:
        with self.assertRaises(ValueError):
            parse_label("not-a-case")
        label = parse_label("re2ob_checkoutservice_cpu_1")
        self.assertEqual((label.service, label.fault), ("checkoutservice", "cpu"))

    def test_classify_fault_rules(self) -> None:
        base = {"s_cpu_rel": 0.0, "s_mem_rel": 0.0, "s_diskio_rel": 0.0,
                "s_socket_rel": 0.0, "s_workload_rel": 0.0}
        self.assertEqual(classify_fault({**base, "s_diskio_rel": 500}, "s"), "disk")
        self.assertEqual(classify_fault({**base, "s_socket_rel": 2.0}, "s"), "socket")
        self.assertEqual(
            classify_fault({**base, "s_mem_rel": 8.0, "s_cpu_rel": 6.0}, "s"), "mem")
        self.assertEqual(classify_fault({**base, "s_cpu_rel": 6.0}, "s"), "cpu")
        self.assertEqual(classify_fault({**base, "s_workload_rel": -0.6}, "s"), "loss")
        self.assertEqual(classify_fault(base, "s"), "delay")

    def test_classify_fault_signatures(self) -> None:
        """Signature rules from RE2-OB error analysis (see data-sources)."""
        base = {"s_cpu_rel": 0.0, "s_mem_rel": 0.0, "s_diskio_rel": 0.0,
                "s_socket_rel": 0.0, "s_workload_rel": 0.0}
        # Memory doubling wins even when CPU burns more (mem stress).
        self.assertEqual(
            classify_fault({**base, "s_mem_rel": 3.0, "s_cpu_rel": 40.0}, "s"),
            "mem")
        # Workload collapse is loss even with socket churn + mem growth.
        self.assertEqual(
            classify_fault({**base, "s_workload_rel": -0.7,
                            "s_socket_rel": 5.0, "s_mem_rel": 2.0}, "s"),
            "loss")
        # Socket count signature wins over secondary CPU burn.
        self.assertEqual(
            classify_fault({**base, "s_socket_rel": 2.0, "s_cpu_rel": 9.0}, "s"),
            "socket")
        # Saturated service: CPU +50% is still the cpu signature.
        self.assertEqual(
            classify_fault({**base, "s_cpu_rel": 0.5,
                            "s_latency-50_rel": 9.0}, "s"), "cpu")
        # Weak loss: socket churn + falling workload, no saturation.
        self.assertEqual(
            classify_fault({**base, "s_socket_rel": 1.0,
                            "s_workload_rel": -0.07}, "s"), "loss")

    def test_delay_root_median_latency_beats_dependency_tail(self) -> None:
        """Checkout-delay pattern: root median slows 20x, deps tail-only."""
        telemetry = {
            "checkoutservice_cpu_z": 1.0, "checkoutservice_mem_z": 0.0,
            "checkoutservice_latency-50_rel": 20.0,
            "checkoutservice_latency-90_rel": 18.0,
            "paymentservice_cpu_z": 0.0, "paymentservice_mem_z": 0.0,
            "paymentservice_latency-50_rel": 1.3,
            "paymentservice_latency-90_rel": 43.0,
            "emailservice_cpu_z": 0.0, "emailservice_mem_z": 0.0,
            "emailservice_latency-50_rel": 0.7,
            "emailservice_latency-90_rel": 47.0,
            "frontend_cpu_z": 0.0, "frontend_mem_z": 0.0,
            "frontend_latency-50_rel": 0.0, "frontend_latency-90_rel": 0.1,
        }
        scores = service_scores(telemetry)
        self.assertEqual(max(scores, key=scores.get), "checkoutservice")

    def test_sock_shop_topology_and_re1_families(self) -> None:
        """Generic services/topology; RE1 latency/load normalized."""
        columns = {
            "time": [0, 1, 2, 3, 4, 5],
            "carts_cpu": [1.0, 1.0, 1.0, 30.0, 30.0, 30.0],
            "carts_mem": [1.0, 1.0, 1.0, 1.1, 1.1, 1.1],
            "carts_latency": [0.01, 0.01, 0.01, 0.05, 0.05, 0.05],
            "carts_load": [10.0, 10.0, 10.0, 9.0, 9.0, 9.0],
            "front-end_cpu": [1.0, 1.0, 1.0, 1.2, 1.2, 1.2],
            "front-end_mem": [1.0, 1.0, 1.0, 1.0, 1.0, 1.0],
            "front-end_latency": [0.02, 0.02, 0.02, 0.06, 0.06, 0.06],
            "front-end_load": [10.0, 10.0, 10.0, 9.5, 9.5, 9.5],
        }
        from secondshift.rcaeval import _normalize_families

        telemetry = _normalize_families(series_signals(columns, inject_time=3))
        self.assertIn("carts_latency-90_rel", telemetry)
        self.assertIn("carts_workload_rel", telemetry)
        scores = service_scores(telemetry)
        self.assertEqual(max(scores, key=scores.get), "carts")

    def test_evaluate_by_suite_groups(self) -> None:
        reports = evaluate_by_suite(self.cases)
        self.assertEqual(list(reports), ["re2ob"])
        self.assertEqual(reports["re2ob"].cases, 3)


class TestSeedPack(unittest.TestCase):
    def test_pack_is_complete_and_attributed(self) -> None:
        entries = load_seedpack(SEEDPACK)
        self.assertGreaterEqual(len(entries), 24)
        for entry in entries:
            self.assertTrue(entry.source_url.startswith("https://"), entry.id)
            self.assertTrue(entry.license_note, entry.id)
            self.assertGreaterEqual(len(entry.symptoms), 2, entry.id)
            self.assertTrue(entry.root_cause and entry.fix, entry.id)

    def test_seed_then_recall_through_triage_and_gate(self) -> None:
        store = InMemoryStore()
        count = seed_store(store, SEEDPACK)
        self.assertGreaterEqual(count, 24)
        # A live incident matching a seeded postmortem's symptoms.
        entry = next(e for e in load_seedpack(SEEDPACK)
                     if e.id == "pm-incidentio-pool")
        incident = Incident(
            id="INC-LIVE-1",
            service=entry.service,
            symptoms=entry.symptoms,
            environment=Environment(
                service_versions={"checkout": "1.4.2"}, config={"pool_size": "20"}
            ),
        )
        metrics = RunMetrics(incident_id=incident.id, path="cold")
        candidates = TriageAgent(store).candidates(incident, metrics)
        self.assertTrue(candidates, "seeded memory must be recalled")
        self.assertEqual(candidates[0][0].incident_id, entry.id)
        chosen, decision, _ = verify_candidates(
            incident, [record for record, _ in candidates]
        )
        # Foreign historical fix: gate informs (verify), never replays.
        self.assertIsNone(chosen)
        self.assertIsNotNone(decision)
        assert decision is not None
        self.assertEqual(decision.outcome, GateOutcome.VERIFY)
        self.assertTrue(any("no environment fingerprint" in r
                            for r in decision.reasons))

    def test_seed_records_carry_no_fingerprint(self) -> None:
        for entry in load_seedpack(SEEDPACK):
            record = entry.to_record()
            self.assertIsNone(record.environment)
            self.assertIsNone(record.recorded_at)
            self.assertTrue(any("source:" in line for line in record.trace))


if __name__ == "__main__":
    unittest.main()
