"""The verification gate: memory that knows when NOT to answer.

Given a live incident and a remembered resolution, decide whether the
remembered fix may be reused — and explain the decision. This is the
differentiator: shared memory without a gate parrots stale fixes.
"""

from __future__ import annotations

from .models import GateDecision, GateOutcome, Incident, MemoryRecord


def verify(incident: Incident, record: MemoryRecord) -> GateDecision:
    reasons: list[str] = []

    symptom_overlap = len(set(incident.symptoms) & set(record.symptoms)) / max(
        len(set(incident.symptoms) | set(record.symptoms)), 1
    )
    reasons.append(f"symptom overlap {symptom_overlap:.2f}")

    if record.environment is None:
        return GateDecision(
            GateOutcome.VERIFY,
            round(symptom_overlap * 0.5, 2),
            tuple(reasons + ["remembered incident has no environment fingerprint"]),
        )

    drift = incident.environment.drift_from(record.environment)
    if not drift:
        reasons.append("environment fingerprint identical")
        score = 0.5 + 0.5 * symptom_overlap
        outcome = GateOutcome.REPLAY if symptom_overlap >= 0.8 else GateOutcome.VERIFY
        return GateDecision(outcome, round(score, 2), tuple(reasons))

    reasons.append("environment drift: " + "; ".join(drift))
    # Drift in the very config the fix touched invalidates reuse outright:
    # the world the fix was verified in no longer exists.
    touched = [d for d in drift if d.startswith("config ") and d.split()[1] in record.verified_fix]
    if touched:
        reasons.append("drift touches config the remembered fix changed")
        reasons.append("refusing remembered fix; investigate fresh")
        return GateDecision(GateOutcome.NONE, 0.1, tuple(reasons))
    score = max(0.0, symptom_overlap - 0.25 * len(drift))
    if score >= 0.6:
        outcome = GateOutcome.RESTORE
    elif score >= 0.35:
        outcome = GateOutcome.VERIFY
    else:
        outcome = GateOutcome.NONE
        reasons.append("refusing remembered fix; investigate fresh")
    return GateDecision(outcome, round(score, 2), tuple(reasons))
