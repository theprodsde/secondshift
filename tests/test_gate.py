import unittest

from secondshift.gate import verify
from secondshift.models import GateOutcome, MemoryRecord
from secondshift.simulator import scenario_a, scenario_b, scenario_c


def record_from(incident) -> MemoryRecord:
    return MemoryRecord(
        incident_id=incident.id,
        service=incident.service,
        symptoms=incident.symptoms,
        root_cause=incident.root_cause,
        verified_fix=incident.verified_fix,
        environment=incident.environment,
    )


class GateTests(unittest.TestCase):
    def test_identical_incident_replays(self):
        decision = verify(scenario_b(), record_from(scenario_a()))
        self.assertEqual(decision.outcome, GateOutcome.REPLAY)
        self.assertGreaterEqual(decision.score, 0.9)

    def test_drifted_environment_is_refused(self):
        decision = verify(scenario_c(), record_from(scenario_a()))
        self.assertEqual(decision.outcome, GateOutcome.NONE)
        self.assertTrue(any("drift" in r for r in decision.reasons))


if __name__ == "__main__":
    unittest.main()
