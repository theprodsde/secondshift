"""Adversarial gate/trace/bench/dashboard tests.

Each test is a way the gate could be fooled or the audit story could
break: partial drift, unrelated drift, missing services, boundary
overlaps, stale memory, conflicting memories, low-confidence recall.
"""

import json
import unittest

from secondshift.agents import handle_incident_traced
from secondshift.bench import (
    format_benchmark_markdown,
    gate_distribution,
    run_benchmark,
    summary,
)
from secondshift.dashboard import demo_traces, render_dashboard
from secondshift.gate import verify, verify_candidates
from secondshift.memory import InMemoryStore
from secondshift.models import Environment, GateOutcome, Incident, MemoryRecord
from secondshift.simulator import BASE_ENV, scenario_a, scenario_b, scenario_c
from secondshift.trace import traces_to_json

NOW = 1_800_000_000.0
DAY = 86400


def record(**overrides) -> MemoryRecord:
    base = {
        "incident_id": "INC-A",
        "service": "checkout",
        "symptoms": scenario_a().symptoms,
        "root_cause": scenario_a().root_cause,
        "verified_fix": scenario_a().verified_fix,
        "environment": BASE_ENV,
        "recorded_at": NOW - DAY,
    }
    base.update(overrides)
    return MemoryRecord(**base)


def incident(env=BASE_ENV, symptoms=None, service="checkout") -> Incident:
    return Incident(
        id="INC-X", service=service,
        symptoms=symptoms if symptoms is not None else scenario_a().symptoms,
        environment=env,
    )


def env_with(versions=None, config=None) -> Environment:
    return Environment(
        service_versions={**BASE_ENV.service_versions, **(versions or {})},
        config={**BASE_ENV.config, **(config or {})},
    )


class DriftClassificationTests(unittest.TestCase):
    def test_unrelated_version_drift_restores(self):
        # notifications is not a checkout dependency and not in the fix.
        d = verify(incident(env_with(versions={"notifications": "2.0.0"})),
                   record(), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.RESTORE)
        self.assertTrue(any("unrelated drift" in r for r in d.reasons))

    def test_untouched_config_drift_restores(self):
        d = verify(incident(env_with(config={"cache_ttl_s": "60"})),
                   record(), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.RESTORE)

    def test_related_version_only_drift_verifies_not_refuses(self):
        d = verify(incident(env_with(versions={"payments": "2.1.0"})),
                   record(), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.VERIFY)
        self.assertTrue(any("major" in r for r in d.reasons))

    def test_compound_drift_refuses(self):
        d = verify(
            incident(env_with(versions={"payments": "2.1.0"},
                              config={"cache_ttl_s": "60"})),
            record(), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.NONE)
        self.assertTrue(any("compound drift" in r for r in d.reasons))

    def test_touched_config_drift_refuses_even_alone(self):
        d = verify(incident(env_with(config={"pool_size": "50"})),
                   record(), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.NONE)
        self.assertTrue(any("pool_size" in r for r in d.reasons))

    def test_missing_related_service_is_major(self):
        versions = {k: v for k, v in BASE_ENV.service_versions.items()
                    if k != "payments"}
        env = Environment(service_versions=versions, config=dict(BASE_ENV.config))
        d = verify(incident(env), record(), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.VERIFY)
        self.assertTrue(any("absent" in r for r in d.reasons))

    def test_extra_unrelated_service_is_minor(self):
        d = verify(incident(env_with(versions={"search": "1.0.0"})),
                   record(), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.RESTORE)

    def test_missing_config_key_the_fix_touched_refuses(self):
        config = {k: v for k, v in BASE_ENV.config.items() if k != "pool_size"}
        env = Environment(service_versions=dict(BASE_ENV.service_versions),
                          config=config)
        d = verify(incident(env), record(), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.NONE)


class BoundaryTests(unittest.TestCase):
    def test_overlap_exactly_half_is_a_candidate(self):
        # 2 shared of 4 union = 0.50 exactly.
        symptoms = (scenario_a().symptoms[0], scenario_a().symptoms[1], "new signal")
        rec = record(symptoms=(scenario_a().symptoms[0], scenario_a().symptoms[1],
                               scenario_a().symptoms[2]))
        # union = {s0,s1,s2,new} = 4, shared = 2 -> 0.5
        d = verify(incident(symptoms=symptoms), rec, now=NOW)
        self.assertNotEqual(d.outcome, GateOutcome.NONE)
        self.assertEqual(d.outcome, GateOutcome.VERIFY)

    def test_overlap_below_half_refuses_despite_identical_env(self):
        symptoms = (scenario_a().symptoms[0], "unrelated a", "unrelated b")
        d = verify(incident(symptoms=symptoms), record(), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.NONE)

    def test_no_fingerprint_never_replays(self):
        d = verify(incident(), record(environment=None), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.VERIFY)

    def test_cross_service_capped_at_verify(self):
        d = verify(incident(service="payments"), record(), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.VERIFY)


class StalenessAndRecallTests(unittest.TestCase):
    def test_fresh_memory_replays(self):
        d = verify(incident(), record(recorded_at=NOW - DAY), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.REPLAY)

    def test_31_day_memory_verifies(self):
        d = verify(incident(), record(recorded_at=NOW - 31 * DAY), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.VERIFY)
        self.assertTrue(any("31 days" in r for r in d.reasons))

    def test_91_day_memory_refused(self):
        d = verify(incident(), record(recorded_at=NOW - 91 * DAY), now=NOW)
        self.assertEqual(d.outcome, GateOutcome.NONE)

    def test_unknown_age_noted_not_assumed_fresh(self):
        d = verify(incident(), record(recorded_at=None), now=NOW)
        self.assertTrue(any("age unknown" in r for r in d.reasons))

    def test_low_recall_refuses(self):
        d = verify(incident(), record(), recall_score=0.2, now=NOW)
        self.assertEqual(d.outcome, GateOutcome.NONE)

    def test_medium_recall_caps_at_verify(self):
        d = verify(incident(), record(), recall_score=0.4, now=NOW)
        self.assertEqual(d.outcome, GateOutcome.VERIFY)

    def test_high_recall_replays(self):
        d = verify(incident(), record(), recall_score=0.9, now=NOW)
        self.assertEqual(d.outcome, GateOutcome.REPLAY)


class ConflictTests(unittest.TestCase):
    def test_conflicting_fixes_refuse_both(self):
        other = record(incident_id="INC-Z",
                       verified_fix="restart db-proxy and pray")
        chosen, decision, evaluated = verify_candidates(
            incident(), [record(), other], now=NOW)
        self.assertIsNone(chosen)
        self.assertEqual(decision.outcome, GateOutcome.NONE)
        self.assertTrue(any("conflicting" in r for r in decision.reasons))
        self.assertEqual(len(evaluated), 2)

    def test_same_fix_duplicates_do_not_conflict(self):
        twin = record(incident_id="INC-A2")
        chosen, decision, _ = verify_candidates(
            incident(), [record(), twin], now=NOW)
        self.assertIsNotNone(chosen)
        self.assertEqual(decision.outcome, GateOutcome.REPLAY)

    def test_clearly_better_memory_wins(self):
        worse = record(incident_id="INC-Z", verified_fix="restart db-proxy",
                       environment=env_with(versions={"notifications": "2.0.0"}))
        chosen, decision, _ = verify_candidates(
            incident(), [worse, record()], now=NOW)
        self.assertEqual(chosen.incident_id, "INC-A")
        self.assertTrue(any("chosen over" in r for r in decision.reasons))

    def test_no_candidates(self):
        chosen, decision, evaluated = verify_candidates(incident(), [], now=NOW)
        self.assertIsNone(chosen)
        self.assertIsNone(decision)
        self.assertEqual(evaluated, [])


class TraceTests(unittest.TestCase):
    def test_demo_traces_serialize_with_gate_reasons(self):
        store = InMemoryStore()
        traces = [handle_incident_traced(i, store)[2]
                  for i in (scenario_a(), scenario_b(), scenario_c())]
        payload = json.loads(traces_to_json(traces))
        runs = payload["runs"]
        self.assertEqual([r["path"] for r in runs], ["cold", "warm", "refused"])
        self.assertIsNone(runs[0]["gate"])
        self.assertEqual(runs[1]["gate"]["outcome"], "replay")
        self.assertEqual(runs[2]["gate"]["outcome"], "none")
        self.assertTrue(any("drift" in reason
                            for reason in runs[2]["gate"]["reasons"]))
        # Candidates carry scores; investigator dead ends are in the trace.
        recall = next(e for e in runs[2]["events"] if e["kind"] == "recall")
        self.assertGreaterEqual(
            recall["detail"]["candidates"][0]["symptom_overlap"], 0.5)
        self.assertTrue(any(e["kind"] == "dead_end" for e in runs[0]["events"]))
        self.assertEqual(runs[1]["metrics"]["tokens_estimate"], 1000)


class BenchSummaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = run_benchmark()

    def test_refusal_and_replay_correctness(self):
        s = summary(self.rows)
        self.assertEqual(s["replay_correct"], "6/6")
        self.assertEqual(s["refusal_correct"], "6/6")
        self.assertEqual(gate_distribution(self.rows)["replay"], 6)
        self.assertEqual(gate_distribution(self.rows)["none"], 6)

    def test_markdown_summary(self):
        md = format_benchmark_markdown(self.rows)
        self.assertIn("| INC-A |", md)
        self.assertIn("81%", md)
        self.assertIn("Drifted incidents refused: **6/6**", md)


class DashboardTests(unittest.TestCase):
    def test_dashboard_renders_real_trace_data(self):
        traces = demo_traces(InMemoryStore())
        page = render_dashboard(traces, run_benchmark())
        self.assertIn("REFUSED — stale fix NOT applied", page)
        self.assertIn("REPLAY — remembered fix applied", page)
        self.assertIn("drift touches config pool_size", page)
        self.assertIn("5800", page)  # cold tokens in chart/table
        self.assertIn("81%", page)
        self.assertNotIn("http://", page.replace("http://127.0.0.1", ""))
        self.assertNotIn("https://", page)  # no external assets/CDN

    def test_dashboard_escapes_html(self):
        traces = demo_traces(InMemoryStore())
        traces[0].symptoms = ["<script>alert(1)</script>"]
        page = render_dashboard(traces, [])
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)


if __name__ == "__main__":
    unittest.main()
