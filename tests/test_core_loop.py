import os
import subprocess
import sys
import unittest
from dataclasses import replace

from secondshift.agents import InvestigatorAgent, handle_incident, stores_for
from secondshift.bench import format_benchmark, run_benchmark
from secondshift.faultgraph import hypotheses_for, reachable_services
from secondshift.meko import MekoClient
from secondshift.memory import InMemoryStore, MekoStore
from secondshift.models import RunMetrics
from secondshift.simulator import (
    all_scenarios,
    benchmark_scenarios,
    scenario_a,
    scenario_c,
)
from tests.test_meko import FakeMekoServer


class SimulatorTests(unittest.TestCase):
    def test_at_least_six_distinct_faults_with_telemetry(self):
        scenarios = benchmark_scenarios()
        self.assertGreaterEqual(len(scenarios), 6)
        self.assertEqual(len({s.root_cause for s in scenarios}), len(scenarios))
        for scenario in all_scenarios():
            self.assertTrue(scenario.telemetry, scenario.id)
            self.assertTrue(scenario.symptoms, scenario.id)

    def test_topology_reachability(self):
        self.assertEqual(
            reachable_services("checkout"),
            ["checkout", "payments", "inventory", "db-proxy"],
        )
        self.assertIn("payments", reachable_services("notifications"))
        self.assertNotIn("notifications", reachable_services("checkout"))


class InvestigatorTests(unittest.TestCase):
    def investigate(self, incident):
        store = InMemoryStore()
        metrics = RunMetrics(incident_id=incident.id, path="cold")
        return InvestigatorAgent(store).run(incident, metrics), metrics

    def test_derives_root_cause_matching_ground_truth_for_all_faults(self):
        for incident in benchmark_scenarios():
            record, _ = self.investigate(incident)
            self.assertEqual(record.root_cause, incident.root_cause, incident.id)
            self.assertEqual(record.verified_fix, incident.verified_fix, incident.id)
            self.assertTrue(record.dead_ends, incident.id)

    def test_telemetry_drives_conclusion_not_ground_truth(self):
        # Same incident shell and (wrong) ground truth as A, but telemetry
        # of the connection-leak fault: investigator must conclude leak.
        lying = replace(
            scenario_a(),
            telemetry=dict(scenario_c().telemetry),
            root_cause="GROUND TRUTH THAT MUST NOT BE ECHOED",
            verified_fix="GROUND TRUTH FIX THAT MUST NOT BE ECHOED",
        )
        record, _ = self.investigate(lying)
        self.assertIn("leaks connections", record.root_cause)
        self.assertNotIn("GROUND TRUTH", record.root_cause)
        self.assertNotIn("GROUND TRUTH", record.verified_fix)

    def test_dead_ends_carry_evidence(self):
        record, _ = self.investigate(scenario_a())
        self.assertTrue(any("ruled out" in d for d in record.dead_ends))
        self.assertTrue(any("against:" in line for line in record.trace))

    def test_hypotheses_only_on_reachable_services(self):
        services = {h.service for h in hypotheses_for("notifications", ("queue",))}
        self.assertNotIn("inventory", services)


class PerAgentIdentityTests(unittest.TestCase):
    def test_meko_roles_get_distinct_agent_ids(self):
        server = FakeMekoServer()
        client = MekoClient(
            endpoint="http://meko.test/mcp", datapack_id="dp-1", transport=server.transport
        )
        stores = stores_for(MekoStore(client=client))
        self.assertEqual(stores.triage.agent_id, "secondshift-triage")
        self.assertEqual(stores.investigator.agent_id, "secondshift-investigator")
        self.assertEqual(stores.fix.agent_id, "secondshift-fix")

        # Full cold->warm flow through the fake Meko datapack.
        cold, _ = handle_incident(scenario_a(), stores=stores)
        from secondshift.simulator import scenario_b

        warm, _ = handle_incident(scenario_b(), stores=stores)
        self.assertEqual((cold.path, warm.path), ("cold", "warm"))
        writers = {
            args["agent_id"]
            for name, args in server.calls
            if name in ("memory_add", "memory_search")
        }
        self.assertEqual(writers, {"secondshift-investigator", "secondshift-triage"})

    def test_inmemory_roles_share_one_store(self):
        base = InMemoryStore()
        stores = stores_for(base)
        self.assertIs(stores.triage, base)
        self.assertIs(stores.investigator, base)


class BenchmarkTests(unittest.TestCase):
    def test_benchmark_cold_then_warm_with_savings(self):
        rows = run_benchmark()
        self.assertGreaterEqual(len(rows), 6)
        for row in rows:
            self.assertEqual(row.cold.path, "cold", row.scenario)
            self.assertEqual(row.warm.path, "warm", row.scenario)
            self.assertGreater(row.token_saving_pct, 50, row.scenario)
            self.assertGreaterEqual(row.cold.elapsed_ms, 0)
        table = format_benchmark(rows)
        self.assertIn("average warm token saving", table)
        self.assertIn("INC-A", table)


class CliTests(unittest.TestCase):
    def run_cli(self, *args, env_extra=None):
        env = {**os.environ, "PYTHONPATH": "src"}
        env.pop("MEKO_ENDPOINT", None)
        env.pop("MEKO_API_KEY", None)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            [sys.executable, "-m", "secondshift", *args],
            check=False, capture_output=True,
            text=True,
            env=env,
        )

    def test_demo_meko_fails_loudly_when_unconfigured(self):
        result = self.run_cli("demo", "--store", "meko")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("MEKO_ENDPOINT", result.stderr)

    def test_bench_cli(self):
        result = self.run_cli("bench")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("average warm token saving", result.stdout)


if __name__ == "__main__":
    unittest.main()


class TriageRelevanceTests(unittest.TestCase):
    def test_weak_symptom_match_is_treated_as_new(self):
        from secondshift.simulator import scenario_inventory_lock

        store = InMemoryStore()
        cold, _ = handle_incident(scenario_a(), store)
        # Different fault, same service: must investigate, not gate-refuse
        # an unrelated memory.
        other, _ = handle_incident(scenario_inventory_lock(), store)
        self.assertEqual(cold.path, "cold")
        self.assertEqual(other.path, "cold")
