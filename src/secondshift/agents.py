"""Three agents, one shared memory, three identities.

Each role gets its own store view: with MekoStore that means its own
agent_id (and conversation) in the same datapack, so recall across agents
is real; with InMemoryStore all roles share the one local store. The
Investigator walks the fault graph and tests hypotheses against telemetry
— it never reads the incident's ground-truth fields.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from .faultgraph import Hypothesis, hypotheses_for
from .gate import MIN_SYMPTOM_OVERLAP, verify, verify_candidates
from .memory import MemoryStore
from .models import (
    GateDecision,
    GateOutcome,
    Incident,
    MemoryRecord,
    RunMetrics,
    symptom_overlap,
)
from .trace import RunTrace, candidate_dict, decision_dict

logger = logging.getLogger(__name__)

# Token estimates per agent step, for the cold/warm comparison. Named in
# one place so demo, bench, and dashboard numbers stay consistent.
TRIAGE_TOKENS = 400
INVESTIGATOR_TOKENS_PER_HYPOTHESIS = 900
FIX_TOKENS = 600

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

    def candidates(
        self, incident: Incident, metrics: RunMetrics
    ) -> list[tuple[MemoryRecord, float]]:
        """All plausible memories with overlap scores, best first.

        The gate, not triage, decides between them — triage returning
        only the top hit would hide conflicting memories from the gate.
        """
        metrics.record_step(tokens=TRIAGE_TOKENS)
        found = []
        for hit in self.store.search(incident):
            overlap = symptom_overlap(incident.symptoms, hit.symptoms)
            if overlap >= MIN_SYMPTOM_OVERLAP:
                found.append((hit, overlap))
        return sorted(found, key=lambda p: -p[1])

    def run(self, incident: Incident, metrics: RunMetrics) -> MemoryRecord | None:
        found = self.candidates(incident, metrics)
        return found[0][0] if found else None


class InvestigatorAgent:
    """Fault-graph walk: generate, test against telemetry, record honestly.

    Hypotheses come from the topology (services reachable from the
    alerting service), ordered by symptom relevance. Each is tested
    against the incident's telemetry; ruled-out hypotheses become dead
    ends with the evidence against them, and the surviving hypothesis —
    most checks passed, relevance breaking ties — supplies the root
    cause and fix. Ground truth on the incident is never consulted.
    """

    def __init__(self, store: MemoryStore) -> None:
        self.store = store

    def run(self, incident: Incident, metrics: RunMetrics) -> MemoryRecord:
        trace: list[str] = []
        dead_ends: list[str] = []
        best: tuple[int, int, Hypothesis, list[str]] | None = None
        for hypothesis in hypotheses_for(incident.service, incident.symptoms):
            metrics.record_step(tokens=INVESTIGATOR_TOKENS_PER_HYPOTHESIS)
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
            recorded_at=time.time(),
        )
        self.store.save(record)
        return record


class FixAgent:
    """Applies a fix only through the verification gate.

    Stateless by design: the gate decision is the only input that can
    authorize applying a remembered fix, so there is no store to
    accidentally read around the gate.
    """

    def run(
        self,
        incident: Incident,
        remembered: MemoryRecord,
        metrics: RunMetrics,
        decision: GateDecision | None = None,
    ) -> tuple[bool, str]:
        metrics.record_step(tokens=FIX_TOKENS)
        if decision is None:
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
    metrics, log, _trace = handle_incident_traced(incident, store, stores=stores)
    return metrics, log


def handle_incident_traced(
    incident: Incident,
    store: MemoryStore | None = None,
    *,
    stores: AgentStores | None = None,
) -> tuple[RunMetrics, list[str], RunTrace]:
    """One full pass: triage -> gate -> fix, or investigate -> fix.

    Pass a single shared `store` (per-role identities are derived) or
    explicit per-role `stores`. Always produces a structured audit
    trace (see trace.py) alongside the human log.
    """
    if stores is None:
        if store is None:
            raise ValueError("handle_incident needs a store or per-role stores")
        stores = stores_for(store)
    log: list[str] = []
    trace = RunTrace.for_incident(incident)
    metrics = RunMetrics(incident_id=incident.id, path="cold")
    started = time.perf_counter()
    triage = TriageAgent(stores.triage)
    investigator = InvestigatorAgent(stores.investigator)
    fixer = FixAgent()

    logger.info("incident %s on %s: triage first", incident.id, incident.service)
    trace.add("system", "alert", f"{incident.id} on {incident.service}",
              symptoms=list(incident.symptoms),
              environment_fingerprint=incident.environment.fingerprint)
    candidates = triage.candidates(incident, metrics)
    if candidates:
        chosen, decision, evaluated = verify_candidates(
            incident, [record for record, _ in candidates]
        )
        overlap_by_id = {record.incident_id: ov for record, ov in candidates}
        trace.add(
            "triage", "recall",
            f"{len(candidates)} candidate memor"
            f"{'y' if len(candidates) == 1 else 'ies'} recalled",
            candidates=[
                candidate_dict(record, overlap_by_id[record.incident_id], dec)
                for record, dec in evaluated
            ],
        )
        if decision is None:  # verify_candidates contract; candidates non-empty
            raise RuntimeError("gate returned no decision for non-empty candidates")
        trace.gate = decision_dict(decision)
        trace.add(
            "gate", "decision",
            f"gate={decision.outcome.value} score={decision.score}",
            **decision_dict(decision),
            chosen=chosen.incident_id if chosen else None,
        )
        if chosen is not None:
            applied, message = fixer.run(incident, chosen, metrics, decision)
            log.append(f"[fix] {message}")
            trace.add("fix", "applied" if applied else "refused", message,
                      fix=chosen.verified_fix if applied else None)
            if applied:
                metrics.path = "warm"
                metrics.elapsed_ms = (time.perf_counter() - started) * 1000
                trace.finish(metrics)
                return metrics, log, trace
        else:
            # Gate refused every candidate (or a conflict): still spend
            # the fix step recording the refusal, as before.
            metrics.record_step(tokens=FIX_TOKENS)
            message = (
                f"gate={decision.outcome.value} score={decision.score} "
                f"({'; '.join(decision.reasons)})"
            )
            log.append(f"[fix] {message}")
            trace.add("fix", "refused", message, fix=None)
        logger.info(
            "incident %s: remembered fix refused (%s), investigating fresh",
            incident.id, decision.outcome.value,
        )
        metrics.path = "refused"
        log.append("[triage] remembered fix refused; investigating fresh")
        trace.add("triage", "escalate",
                  "remembered fix refused; investigating fresh")
    else:
        trace.add("triage", "recall", "no candidate memories; incident is new",
                  candidates=[])

    record = investigator.run(incident, metrics)
    logger.info("incident %s: root cause derived, resolution saved", incident.id)
    for line in record.trace:
        kind = "hypothesis" if line.startswith("hypothesis") else "finding"
        trace.add("investigator", kind, line.strip())
    for dead in record.dead_ends:
        trace.add("investigator", "dead_end", dead)
    trace.add("investigator", "root_cause", record.root_cause,
              dead_ends=record.dead_ends)
    log.append(f"[investigator] root cause: {record.root_cause}")
    log.append(f"[investigator] dead ends ruled out: {len(record.dead_ends)}")
    log.append(f"[fix] applied after investigation: {record.verified_fix}")
    trace.add("fix", "applied", f"applied after investigation: {record.verified_fix}",
              fix=record.verified_fix)
    trace.add("system", "memory_write",
              f"resolution for {incident.id} written to shared memory",
              incident_id=incident.id)
    metrics.elapsed_ms = (time.perf_counter() - started) * 1000
    trace.finish(metrics)
    return metrics, log, trace
