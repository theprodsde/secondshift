"""The verification gate: memory that knows when NOT to answer.

Given a live incident and a remembered resolution, decide whether the
remembered fix may be reused — and explain the decision. This is the
differentiator: shared memory without a gate parrots stale fixes.

Rules, in the order they are applied (each appends a human-readable
reason, so the audit trace can answer "why?" without re-running):

1. Symptom overlap below 0.5 is not the same incident -> ``none``,
   whatever the environment says. Exactly 0.5 is a candidate.
2. A memory with no environment fingerprint can never replay: capped
   at ``verify``.
3. Drift is classified per item, not counted blindly:
   - config drift in a key the remembered fix itself changed -> ``none``
     (the world the fix was verified in no longer exists);
   - version drift on a related service (the incident's service, the
     remembered service, a service named in the fix/root cause, or a
     dependency of the alerting service) is major; unrelated, minor;
   - config drift the fix did not touch is minor;
   - a related service appearing/disappearing is major; unrelated, minor;
   - version *and* config drift together, with at least one major item,
     -> ``none`` (partial drift gets partial credit; compound does not).
4. Memory age: older than 30 days caps at ``verify``; older than 90
   days -> ``none``. Unknown age is noted, not assumed fresh.
5. Recall confidence (when the store reports one): below 0.3 ->
   ``none``; below 0.5 caps at ``verify``.
6. Conflicting memories (see ``verify_candidates``): two applicable
   records with different fixes and near-equal scores refuse both —
   picking one silently is how stale fixes win coin flips.

Score is 0..1, explainable from the reasons: start from symptom
overlap, deduct per drift item by severity, cap by outcome.
"""

from __future__ import annotations

import logging
import re
import time

from .faultgraph import reachable_services
from .models import GateDecision, GateOutcome, Incident, MemoryRecord, symptom_overlap

__all__ = ["symptom_overlap", "verify", "verify_candidates"]

MIN_SYMPTOM_OVERLAP = 0.5
REPLAY_OVERLAP = 0.8
STALE_VERIFY_DAYS = 30
STALE_REFUSE_DAYS = 90
LOW_RECALL_REFUSE = 0.3
LOW_RECALL_VERIFY = 0.5
CONFLICT_SCORE_WINDOW = 0.1
# Score arithmetic, named so the audit reasons and the numbers cannot drift
# apart silently: deductions by drift severity, caps by outcome below.
MAJOR_DRIFT_DEDUCTION = 0.3
MINOR_DRIFT_DEDUCTION = 0.08
CROSS_SERVICE_DEDUCTION = 0.15
STALE_DEDUCTION = 0.1
LOW_RECALL_DEDUCTION = 0.1
MIN_APPLICABLE_SCORE = 0.35
SECONDS_PER_DAY = 86400

logger = logging.getLogger(__name__)

_RANK = {
    GateOutcome.REPLAY: 3,
    GateOutcome.RESTORE: 2,
    GateOutcome.VERIFY: 1,
    GateOutcome.NONE: 0,
}
_SCORE_CAP = {
    GateOutcome.REPLAY: 1.0,
    GateOutcome.RESTORE: 0.85,
    GateOutcome.VERIFY: 0.6,
    GateOutcome.NONE: 0.35,
}


def _cap(outcome: GateOutcome, ceiling: GateOutcome) -> GateOutcome:
    return outcome if _RANK[outcome] <= _RANK[ceiling] else ceiling


def _mentions(text: str, name: str) -> bool:
    return re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text) is not None


def verify(
    incident: Incident,
    record: MemoryRecord,
    *,
    recall_score: float | None = None,
    now: float | None = None,
) -> GateDecision:
    """Gate one remembered record against a live incident.

    ``recall_score`` is the store's confidence in the match, when it
    reports one (semantic search). ``now`` is injectable for tests.
    """
    reasons: list[str] = []
    overlap = symptom_overlap(incident.symptoms, record.symptoms)
    reasons.append(f"symptom overlap {overlap:.2f}")

    if overlap < MIN_SYMPTOM_OVERLAP:
        reasons.append(
            f"overlap below {MIN_SYMPTOM_OVERLAP:.2f}: not the same incident; "
            "refusing remembered fix; investigate fresh"
        )
        return GateDecision(GateOutcome.NONE, round(overlap * 0.5, 2), tuple(reasons))

    if recall_score is not None and recall_score < LOW_RECALL_REFUSE:
        reasons.append(
            f"recall confidence {recall_score:.2f} below {LOW_RECALL_REFUSE:.2f}: "
            "low-confidence recall; refusing remembered fix; investigate fresh"
        )
        return GateDecision(GateOutcome.NONE, round(overlap * 0.3, 2), tuple(reasons))

    age_days: float | None = None
    if record.recorded_at is not None:
        age_days = ((now if now is not None else time.time()) - record.recorded_at) / SECONDS_PER_DAY
        if age_days > STALE_REFUSE_DAYS:
            reasons.append(
                f"memory is {age_days:.0f} days old (limit {STALE_REFUSE_DAYS}): "
                "stale memory; refusing remembered fix; investigate fresh"
            )
            return GateDecision(GateOutcome.NONE, 0.15, tuple(reasons))

    score = 0.5 + 0.5 * overlap
    outcome = GateOutcome.REPLAY if overlap >= REPLAY_OVERLAP else GateOutcome.VERIFY
    if outcome is GateOutcome.VERIFY:
        reasons.append(
            f"overlap below {REPLAY_OVERLAP:.2f}: plausible match, check before applying"
        )

    if record.service != incident.service:
        reasons.append(
            f"remembered incident was on {record.service}, this one is on "
            f"{incident.service}: cross-service reuse needs verification"
        )
        outcome = _cap(outcome, GateOutcome.VERIFY)
        score -= CROSS_SERVICE_DEDUCTION

    if record.environment is None:
        reasons.append("remembered incident has no environment fingerprint")
        outcome = _cap(outcome, GateOutcome.VERIFY)
        score = min(score, overlap * 0.5 + 0.25)
    else:
        drift = incident.environment.drift_items(record.environment)
        if not drift:
            reasons.append("environment fingerprint identical")
        else:
            reasons.append("environment drift: " + "; ".join(str(d) for d in drift))
            related = set(reachable_services(incident.service)) | {record.service}
            major = minor = 0
            kinds: set[str] = set()
            for item in drift:
                kinds.add(item.kind)
                if item.kind == "config" and _mentions(record.verified_fix, item.name):
                    reasons.append(
                        f"drift touches config {item.name}, which the remembered "
                        "fix changed: refusing remembered fix; investigate fresh"
                    )
                    return GateDecision(GateOutcome.NONE, 0.1, tuple(reasons))
                if item.kind == "version" and (
                    item.name in related
                    or _mentions(record.verified_fix, item.name)
                    or _mentions(record.root_cause, item.name)
                ):
                    major += 1
                    label = "absent-service drift" if item.absent else "related version drift"
                    reasons.append(f"{label}: {item} (major)")
                elif item.absent and item.kind == "version":
                    minor += 1
                    reasons.append(f"unrelated service appeared/disappeared: {item} (minor)")
                else:
                    minor += 1
                    reasons.append(f"unrelated drift: {item} (minor)")
            score -= MAJOR_DRIFT_DEDUCTION * major + MINOR_DRIFT_DEDUCTION * minor
            if major and len(kinds) > 1:
                reasons.append(
                    "compound drift (version and config) with a major item: "
                    "refusing remembered fix; investigate fresh"
                )
                return GateDecision(
                    GateOutcome.NONE, round(max(0.05, min(score, 0.3)), 2), tuple(reasons)
                )
            if major:
                outcome = _cap(outcome, GateOutcome.VERIFY)
                reasons.append("major drift: verify before applying, do not replay")
            elif minor:
                outcome = _cap(outcome, GateOutcome.RESTORE)
                reasons.append("only minor drift: restore with adjustments")

    if age_days is not None and age_days < 0:
        # Clock skew between writer and reader; treat as just-recorded
        # but say so, rather than reporting a negative age as freshness.
        reasons.append("memory timestamp is in the future (clock skew); age treated as 0")
        age_days = 0.0
    if age_days is None:
        reasons.append("memory age unknown (no recorded_at)")
    elif age_days > STALE_VERIFY_DAYS:
        reasons.append(
            f"memory is {age_days:.0f} days old (over {STALE_VERIFY_DAYS}): "
            "stale enough to require verification"
        )
        outcome = _cap(outcome, GateOutcome.VERIFY)
        score -= STALE_DEDUCTION
    else:
        reasons.append(f"memory age {age_days:.1f} days")

    if recall_score is not None:
        reasons.append(f"recall confidence {recall_score:.2f}")
        if recall_score < LOW_RECALL_VERIFY:
            reasons.append("low-confidence recall: verify before applying")
            outcome = _cap(outcome, GateOutcome.VERIFY)
            score -= LOW_RECALL_DEDUCTION

    if score < MIN_APPLICABLE_SCORE and outcome is not GateOutcome.NONE:
        outcome = GateOutcome.NONE
        reasons.append(f"score below {MIN_APPLICABLE_SCORE}: refusing remembered fix; investigate fresh")
    score = max(0.0, min(score, _SCORE_CAP[outcome]))
    decision = GateDecision(outcome, round(score, 2), tuple(reasons))
    logger.debug(
        "gate %s vs %s: %s score=%.2f", incident.id, record.incident_id,
        outcome.value, decision.score,
    )
    return decision


def verify_candidates(
    incident: Incident,
    records: list[MemoryRecord],
    *,
    recall_scores: list[float | None] | None = None,
    now: float | None = None,
) -> tuple[MemoryRecord | None, GateDecision | None, list[tuple[MemoryRecord, GateDecision]]]:
    """Gate every candidate; pick one, refuse conflicts, explain all.

    Returns (chosen record or None, its decision or the conflict/refusal
    decision, every (record, decision) pair for the audit trace).
    """
    if recall_scores is not None and len(recall_scores) != len(records):
        raise ValueError(
            f"recall_scores has {len(recall_scores)} entries for "
            f"{len(records)} records; refusing to guess the pairing"
        )
    scores = recall_scores or [None] * len(records)
    evaluated = [
        (record, verify(incident, record, recall_score=score, now=now))
        for record, score in zip(records, scores)
    ]
    if not evaluated:
        return None, None, []
    applicable = [
        (r, d) for r, d in evaluated
        if d.outcome in (GateOutcome.REPLAY, GateOutcome.RESTORE)
    ]
    if not applicable:
        best = max(evaluated, key=lambda p: p[1].score)
        return None, best[1], evaluated
    applicable.sort(key=lambda p: -p[1].score)
    top_record, top_decision = applicable[0]
    rivals = [
        (r, d) for r, d in applicable[1:]
        if r.verified_fix != top_record.verified_fix
        and top_decision.score - d.score <= CONFLICT_SCORE_WINDOW
    ]
    if rivals:
        rival, rival_decision = rivals[0]
        decision = GateDecision(
            GateOutcome.NONE,
            round(min(top_decision.score, 0.35), 2),
            (
                (f"conflicting memories: {top_record.incident_id} "
                f"({top_decision.outcome.value}, score {top_decision.score}) and "
                f"{rival.incident_id} ({rival_decision.outcome.value}, "
                f"score {rival_decision.score}) match with different fixes"),
                "refusing both; investigate fresh rather than pick by coin flip",
            ),
        )
        return None, decision, evaluated
    if len(applicable) > 1:
        reasons = top_decision.reasons + (
            (f"chosen over {len(applicable) - 1} other applicable "
            f"memor{'y' if len(applicable) == 2 else 'ies'} by gate score"),
        )
        top_decision = GateDecision(top_decision.outcome, top_decision.score, reasons)
    return top_record, top_decision, evaluated
