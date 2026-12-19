"""Three agents, one shared memory, three identities.

Each role gets its own store view: with MekoStore that means its own
agent_id (and conversation) in the same datapack, so recall across agents
is real; with InMemoryStore all roles share the one local store. The
Investigator walks the fault graph and tests hypotheses against telemetry
— it never reads the incident's ground-truth fields.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from .faultgraph import hypotheses_for
from .gate import verify
from .memory import MemoryStore
from .models import GateOutcome, Incident, MemoryRecord, RunMetrics

ROLE_AGENT_IDS = {
    "triage": "secondshift-triage",
    "investigator": "secondshift-investigator",
    "fix": "secondshift-fix",
}


@dataclass
class AgentStores:
    triage: MemoryStore
    investigator: MemoryStore
    fix: MemoryStore


def stores_for(base: MemoryStore) -> AgentStores:
    """Per-role store views over one shared memory.

    Backends that support agent identity (MekoStore.with_agent) get a
    distinct agent_id per role; plain stores are shared as-is.
    """
    with_agent = getattr(base, "with_agent", None)
    if with_agent is None:
        return AgentStores(triage=base, investigator=base, fix=base)
    return AgentStores(
        triage=with_agent(ROLE_AGENT_IDS["triage"]),
        investigator=with_agent(ROLE_AGENT_IDS["investigator"]),
        fix=with_agent(ROLE_AGENT_IDS["fix"]),
    )


class TriageAgent:
    """Searches shared memory before anyone investigates anything."""

    def __init__(self, store: MemoryStore) -> None:
        self.store = store

    # Semantic search returns near neighbours; only a strong symptom
    # match counts as "we have seen this incident". Below this, triage
    # treats the incident as new instead of letting the gate refuse a
    # memory that was never really a candidate.
    MIN_SYMPTOM_OVERLAP = 0.5

    def run(self, incident: Incident, metrics: RunMetrics) -> MemoryRecord | None:
        metrics.record_step(tokens=400)
        for hit in self.store.search(incident):
            overlap = len(set(incident.symptoms) & set(hit.symptoms)) / max(
                len(set(incident.symptoms) | set(hit.symptoms)), 1
            )
            if overlap >= self.MIN_SYMPTOM_OVERLAP:
                return hit
        return None


class InvestigatorAgent:
    """Fault-graph walk: generate, test against telemetry, record honestly.

    Hypotheses come from the topology (services reachable from the
    alerting service), ordered by symptom relevance. Each is tested
    against the incident's telemetry; ruled-out hypotheses become dead
    ends with the evidence against them, and the surviving hypothesis —
    most checks passed, relevance breaking ties — supplies the root
    cause and fix. Ground truth on the incident is never consulted.
    """

    TOKENS_PER_HYPOTHESIS = 900

    def __init__(self, store: MemoryStore) -> None:
        self.store = store

    def run(self, incident: Incident, metrics: RunMetrics) -> MemoryRecord:
        trace: list[str] = []
        dead_ends: list[str] = []
        best = None  # (passed, relevance, hypothesis, evidence)
        for hypothesis in hypotheses_for(incident.service, incident.symptoms):
            metrics.record_step(tokens=self.TOKENS_PER_HYPOTHESIS)
            passed, evidence = hypothesis.test(incident.telemetry)
            total = len(hypothesis.checks)
            trace.append(
                f"hypothesis {hypothesis.id} ({hypothesis.service}): "
                f"{passed}/{total} checks passed"
            )
            trace.extend(f"  {line}" for line in evidence)
            if passed == total:
                candidate = (passed, hypothesis.relevance(incident.symptoms), hypothesis, evidence)
                if best is None or candidate[:2] > best[:2]:
                    if best is not None:
                        dead_ends.append(
                            f"{best[2].title} — also fit, weaker symptom match"
                        )
                    best = candidate
                else:
                    dead_ends.append(
                        f"{hypothesis.title} — also fit, weaker symptom match"
                    )
            else:
                against = [line for line in evidence if line.startswith("against: ")]
                dead_ends.append(
                    f"{hypothesis.title} — ruled out: {'; '.join(against)}"
                )
        if best is None:
            raise RuntimeError(
                f"no hypothesis survived telemetry for {incident.id}; "
                "escalate to a human with the trace"
            )
        hypothesis = best[2]
        trace.append(
            f"root cause derived: {hypothesis.root_cause} "
            f"(hypothesis {hypothesis.id}, all checks passed)"
        )
        record = MemoryRecord(
            incident_id=incident.id,
            service=incident.service,
            symptoms=incident.symptoms,
            root_cause=hypothesis.root_cause,
            verified_fix=hypothesis.verified_fix,
            dead_ends=dead_ends,
            environment=incident.environment,
            trace=trace,
        )
        self.store.save(record)
        return record


class FixAgent:
    """Applies a fix only through the verification gate."""

    def __init__(self, store: MemoryStore | None = None) -> None:
        self.store = store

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
    incident: Incident,
    store: MemoryStore | None = None,
    *,
    stores: AgentStores | None = None,
) -> tuple[RunMetrics, list[str]]:
    """One full pass: triage -> (gate -> fix) or investigate -> fix.

    Pass a single shared `store` (per-role identities are derived) or
    explicit per-role `stores`.
    """
    if stores is None:
        if store is None:
            raise ValueError("handle_incident needs a store or per-role stores")
        stores = stores_for(store)
    log: list[str] = []
    metrics = RunMetrics(incident_id=incident.id, path="cold")
    started = time.perf_counter()
    triage = TriageAgent(stores.triage)
    investigator = InvestigatorAgent(stores.investigator)
    fixer = FixAgent(stores.fix)

    remembered = triage.run(incident, metrics)
    if remembered is not None:
        applied, message = fixer.run(incident, remembered, metrics)
        log.append(f"[fix] {message}")
        if applied:
            metrics.path = "warm"
            metrics.elapsed_ms = (time.perf_counter() - started) * 1000
            return metrics, log
        metrics.path = "refused"
        log.append("[triage] remembered fix refused; investigating fresh")

    record = investigator.run(incident, metrics)
    log.append(f"[investigator] root cause: {record.root_cause}")
    log.append(f"[investigator] dead ends ruled out: {len(record.dead_ends)}")
    log.append(f"[fix] applied after investigation: {record.verified_fix}")
    metrics.elapsed_ms = (time.perf_counter() - started) * 1000
    return metrics, log
