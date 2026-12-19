"""Three agents, one shared memory.

Skeleton implementations are deterministic so the demo is reliable and the
metrics are comparable. LLM-backed reasoning slots into Investigator first;
the contracts (inputs, memory writes, traces) stay the same.
"""

from __future__ import annotations

from .gate import verify
from .memory import MemoryStore
from .models import GateOutcome, Incident, MemoryRecord, RunMetrics


class TriageAgent:
    """Searches shared memory before anyone investigates anything."""

    def __init__(self, store: MemoryStore) -> None:
        self.store = store

    def run(self, incident: Incident, metrics: RunMetrics) -> MemoryRecord | None:
        metrics.record_step(tokens=400)
        hits = self.store.search(incident)
        return hits[0] if hits else None


class InvestigatorAgent:
    """Works the fault from scratch and writes what it learns to memory."""

    def __init__(self, store: MemoryStore) -> None:
        self.store = store

    def run(self, incident: Incident, metrics: RunMetrics) -> MemoryRecord:
        trace: list[str] = []
        # Skeleton of the fault-graph walk: each hypothesis costs steps/tokens.
        for hypothesis in (
            "db-proxy saturated?",
            "downstream payments slow?",
            "connection pool exhausted?",
        ):
            metrics.record_step(tokens=1800)
            trace.append(f"hypothesis checked: {hypothesis}")
        record = MemoryRecord(
            incident_id=incident.id,
            service=incident.service,
            symptoms=incident.symptoms,
            root_cause=incident.root_cause,
            verified_fix=incident.verified_fix,
            dead_ends=["restart db-proxy (symptoms returned in 5 min)"],
            environment=incident.environment,
            trace=trace + [f"root cause verified: {incident.root_cause}"],
        )
        self.store.save(record)
        return record


class FixAgent:
    """Applies a fix only through the verification gate."""

    def run(
        self,
        incident: Incident,
        remembered: MemoryRecord,
        metrics: RunMetrics,
    ) -> tuple[bool, str]:
        metrics.record_step(tokens=600)
        decision = verify(incident, remembered)
        if decision.outcome in (GateOutcome.REPLAY, GateOutcome.RESTORE):
            return True, (
                f"gate={decision.outcome.value} score={decision.score} "
                f"({'; '.join(decision.reasons)}); applied: {remembered.verified_fix}"
            )
        return False, (
            f"gate={decision.outcome.value} score={decision.score} "
            f"({'; '.join(decision.reasons)})"
        )


def handle_incident(
    incident: Incident, store: MemoryStore
) -> tuple[RunMetrics, list[str]]:
    """One full pass: triage -> (gate -> fix) or investigate -> fix."""
    log: list[str] = []
    metrics = RunMetrics(incident_id=incident.id, path="cold")
    triage, investigator, fixer = TriageAgent(store), InvestigatorAgent(store), FixAgent()

    remembered = triage.run(incident, metrics)
    if remembered is not None:
        applied, message = fixer.run(incident, remembered, metrics)
        log.append(f"[fix] {message}")
        if applied:
            metrics.path = "warm"
            return metrics, log
        metrics.path = "refused"
        log.append("[triage] remembered fix refused; investigating fresh")

    record = investigator.run(incident, metrics)
    log.append(f"[investigator] root cause: {record.root_cause}")
    log.append(f"[fix] applied after investigation: {record.verified_fix}")
    return metrics, log
