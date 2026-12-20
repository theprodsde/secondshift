"""Cold-vs-warm-vs-drifted benchmark over every simulator fault.

Each scenario runs three times against one store, in order:
  cold    — fresh memory, investigate from scratch;
  warm    — identical fault, identical environment: gate must replay;
  drifted — same symptoms, compound environment drift (related version
            bump + config change): gate must refuse (``none``).

Token/step numbers are deterministic; elapsed ms is measured wall time.
The summary reports gate outcome distribution and refusal/replay
correctness, so the submission numbers include "never re-applies a
stale fix", not just "faster when warm".
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypedDict

from .agents import handle_incident_traced
from .memory import InMemoryStore, MemoryStore
from .models import Environment, Incident, RunMetrics
from .simulator import benchmark_scenarios
from .trace import RunTrace


@dataclass
class BenchRow:
    scenario: str
    cold: RunMetrics
    warm: RunMetrics
    drifted: RunMetrics | None = None
    warm_gate: str | None = None     # gate outcome on the warm run
    drifted_gate: str | None = None  # gate outcome on the drifted run
    traces: list[RunTrace] = field(default_factory=list)

    @property
    def token_saving_pct(self) -> float:
        if not self.cold.tokens_estimate:
            return 0.0
        return 100 * (1 - self.warm.tokens_estimate / self.cold.tokens_estimate)

    @property
    def replay_correct(self) -> bool:
        return self.warm_gate == "replay" and self.warm.path == "warm"

    @property
    def refusal_correct(self) -> bool:
        return self.drifted_gate == "none" and (
            self.drifted is not None and self.drifted.path == "refused"
        )


def _twin(incident: Incident, suffix: str, environment: Environment) -> Incident:
    return Incident(
        id=incident.id + suffix,
        service=incident.service,
        symptoms=incident.symptoms,
        environment=environment,
        telemetry=dict(incident.telemetry),
        root_cause=incident.root_cause,
        verified_fix=incident.verified_fix,
    )


def _drifted_env(incident: Incident) -> Environment:
    """Compound drift: bump the alerting service, change a config value.

    Deterministic and scenario-independent, so refusal correctness is
    measured the same way for every fault.
    """
    env = incident.environment
    versions = dict(env.service_versions)
    versions[incident.service] = versions.get(incident.service, "0.0.0") + "+drift"
    config = dict(env.config)
    config["pool_size"] = "999" if config.get("pool_size") != "999" else "111"
    return Environment(service_versions=versions, config=config)


def run_benchmark(
    store_factory: Callable[[], MemoryStore] = InMemoryStore,
) -> list[BenchRow]:
    rows = []
    for incident in benchmark_scenarios():
        store: MemoryStore = store_factory()
        cold, _, cold_trace = handle_incident_traced(incident, store)
        warm, _, warm_trace = handle_incident_traced(
            _twin(incident, "-again", incident.environment), store
        )
        drifted, _, drifted_trace = handle_incident_traced(
            _twin(incident, "-drifted", _drifted_env(incident)), store
        )
        rows.append(BenchRow(
            scenario=incident.id, cold=cold, warm=warm, drifted=drifted,
            warm_gate=(warm_trace.gate or {}).get("outcome"),
            drifted_gate=(drifted_trace.gate or {}).get("outcome"),
            traces=[cold_trace, warm_trace, drifted_trace],
        ))
    return rows


def gate_distribution(rows: list[BenchRow]) -> Counter:
    """Gate outcomes across every gated run (warm + drifted)."""
    counts: Counter = Counter()
    for row in rows:
        for outcome in (row.warm_gate, row.drifted_gate):
            if outcome:
                counts[outcome] += 1
    return counts


class BenchSummary(TypedDict):
    scenarios: int
    avg_warm_token_saving_pct: float
    replay_correct: str
    refusal_correct: str
    gate_distribution: dict[str, int]


def summary(rows: list[BenchRow]) -> BenchSummary:
    n = len(rows)
    return {
        "scenarios": n,
        "avg_warm_token_saving_pct": (
            round(sum(r.token_saving_pct for r in rows) / n, 1) if n else 0.0
        ),
        "replay_correct": f"{sum(r.replay_correct for r in rows)}/{n}",
        "refusal_correct": f"{sum(r.refusal_correct for r in rows)}/{n}",
        "gate_distribution": dict(sorted(gate_distribution(rows).items())),
    }


def format_benchmark(rows: list[BenchRow]) -> str:
    lines = [
        f"{'scenario':<10} {'path':<8} {'gate':<8} {'steps':>5} {'tokens':>7} {'ms':>8} {'saving':>7}",
        "-" * 62,
    ]
    for row in rows:
        runs = [(row.cold, "-"), (row.warm, row.warm_gate or "-")]
        if row.drifted is not None:
            runs.append((row.drifted, row.drifted_gate or "-"))
        for metrics, gate in runs:
            saving = f"{row.token_saving_pct:.0f}%" if metrics.path == "warm" else "-"
            lines.append(
                f"{row.scenario:<10} {metrics.path:<8} {gate:<8} {metrics.steps:>5} "
                f"{metrics.tokens_estimate:>7} {metrics.elapsed_ms:>8.1f} {saving:>7}"
            )
    if rows:
        s = summary(rows)
        dist = ", ".join(f"{k}={v}" for k, v in s["gate_distribution"].items())
        lines += [
            "-" * 62,
            f"average warm token saving: {s['avg_warm_token_saving_pct']:.0f}%",
            f"gate outcomes (warm+drifted): {dist}",
            f"identical incidents replayed: {s['replay_correct']}",
            f"drifted incidents refused:   {s['refusal_correct']}",
        ]
    return "\n".join(lines)


def format_benchmark_markdown(rows: list[BenchRow]) -> str:
    """Submission-ready table + summary (deterministic numbers only)."""
    lines = [
        ("| Scenario | Cold steps | Cold tokens | Warm steps | Warm tokens | "
        "Warm saving | Warm gate | Drifted gate |"),
        "|---|---:|---:|---:|---:|---:|---|---|",
    ]
    for row in rows:
        lines.append(
            f"| {row.scenario} | {row.cold.steps} | {row.cold.tokens_estimate} | "
            f"{row.warm.steps} | {row.warm.tokens_estimate} | "
            f"{row.token_saving_pct:.0f}% | {row.warm_gate or '-'} | "
            f"{row.drifted_gate or '-'} |"
        )
    if rows:
        s = summary(rows)
        dist = ", ".join(f"{k} {v}" for k, v in s["gate_distribution"].items())
        lines += [
            "",
            f"- Average warm token saving: **{s['avg_warm_token_saving_pct']:.0f}%**",
            f"- Gate outcomes across warm+drifted runs: {dist}",
            f"- Identical incidents replayed: **{s['replay_correct']}**",
            f"- Drifted incidents refused: **{s['refusal_correct']}**",
        ]
    return "\n".join(lines)
