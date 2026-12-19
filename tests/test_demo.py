import unittest

from secondshift.agents import handle_incident
from secondshift.memory import InMemoryStore
from secondshift.simulator import scenario_a, scenario_b, scenario_c


class DemoFlowTests(unittest.TestCase):
    def test_cold_warm_refused(self):
        store = InMemoryStore()
        cold, _ = handle_incident(scenario_a(), store)
        warm, _ = handle_incident(scenario_b(), store)
        refused, log = handle_incident(scenario_c(), store)

        self.assertEqual(cold.path, "cold")
        self.assertEqual(warm.path, "warm")
        self.assertEqual(refused.path, "refused")
        self.assertLess(warm.tokens_estimate, cold.tokens_estimate)
        self.assertTrue(any("refused" in line for line in log))


if __name__ == "__main__":
    unittest.main()
