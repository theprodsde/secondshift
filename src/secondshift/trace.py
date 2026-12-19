"""Structured decision trace: the audit record for one incident run.

Every run produces a RunTrace — triage candidates with scores, the gate
decision with reasons, investigator hypotheses and dead ends, the fix
applied or refused, and metrics. It serializes to plain JSON, which is
what the dashboard renders and what Theme 07 (auditability) judges:
"why did the agent do that?" is answerable from this file alone.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

from .models import GateDecision, Incident, MemoryRecord, RunMetrics

SCHEMA = "secondshift.trace.v1"


@dataclass
class TraceEvent:
    seq: int
    agent: str  # triage | gate | investigator | fix | system
    kind: str
    summary: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass
class RunTrace:
    incident_id: str
    service: str
    symptoms: list[str]
    environment_fingerprint: str
    path: str = "cold"  # cold | warm | refused
    events: list[TraceEvent] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    gate: dict[str, Any] | None = None
    schema: str = SCHEMA

    @classmethod
    def for_incident(cls, incident: Incident) -> "RunTrace":
        return cls(
            incident_id=incident.id,
            service=incident.service,
            symptoms=list(incident.symptoms),
            environment_fingerprint=incident.environment.fingerprint,
        )

    def add(self, agent: str, kind: str, summary: str, **detail: Any) -> TraceEvent:
        event = TraceEvent(
            seq=len(self.events) + 1, agent=agent, kind=kind,
            summary=summary, detail=detail,
        )
        self.events.append(event)
        return event

    def finish(self, metrics: RunMetrics) -> None:
        self.path = metrics.path
        self.metrics = {
            "path": metrics.path,
            "steps": metrics.steps,
            "tokens_estimate": metrics.tokens_estimate,
            "elapsed_ms": round(metrics.elapsed_ms, 2),
        }

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self, **kwargs: Any) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=True, **kwargs)


def decision_dict(decision: GateDecision) -> dict[str, Any]:
    return {
        "outcome": decision.outcome.value,
        "score": decision.score,
        "reasons": list(decision.reasons),
    }


def candidate_dict(
    record: MemoryRecord, overlap: float, decision: GateDecision | None
) -> dict[str, Any]:
    return {
        "incident_id": record.incident_id,
        "service": record.service,
        "symptom_overlap": round(overlap, 3),
        "root_cause": record.root_cause,
        "verified_fix": record.verified_fix,
        "environment_fingerprint": (
            record.environment.fingerprint if record.environment else None
        ),
        "gate": decision_dict(decision) if decision else None,
    }


def traces_to_json(traces: list[RunTrace]) -> str:
    return json.dumps(
        {"schema": SCHEMA, "runs": [t.to_dict() for t in traces]},
        indent=2, sort_keys=True,
    )
