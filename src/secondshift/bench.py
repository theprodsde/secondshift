"""Cold-vs-warm benchmark over every simulator fault.

Each scenario runs cold against a fresh store, then warm (same fault,
same environment, new incident id) against the memory the cold run wrote.
Token/step numbers are deterministic; elapsed ms is measured wall time.
"""

from __future__ import annotations

from dataclasses import dataclass

from .agents import handle_incident
from .memory import InMemoryStore, MemoryStore
from .models import Incident, RunMetrics
from .simulator import benchmark_scenarios


@dataclass
class BenchRow:
    scenario: str
    cold: RunMetrics
    warm: RunMetrics

    @property
    def token_saving_pct(self) -> float:
        if not self.cold.tokens_estimate:
            return 0.0
        return 100 * (1 - self.warm.tokens_estimate / self.cold.tokens_estimate)


def _warm_twin(incident: Incident) -> Incident:
    return Incident(
        id=incident.id + "-again",
        service=incident.service,
        symptoms=incident.symptoms,
        environment=incident.environment,
        telemetry=dict(incident.telemetry),
        root_cause=incident.root_cause,
        verified_fix=incident.verified_fix,
    )


def run_benchmark(store_factory=InMemoryStore) -> list[BenchRow]:
    rows = []
    for incident in benchmark_scenarios():
        store: MemoryStore = store_factory()
        cold, _ = handle_incident(incident, store)
        warm, _ = handle_incident(_warm_twin(incident), store)
        rows.append(BenchRow(scenario=incident.id, cold=cold, warm=warm))
    return rows


def format_benchmark(rows: list[BenchRow]) -> str:
    lines = [
        f"{'scenario':<10} {'path':<8} {'steps':>5} {'tokens':>7} {'ms':>8} {'saving':>7}",
        "-" * 52,
    ]
    for row in rows:
        for metrics in (row.cold, row.warm):
            saving = f"{row.token_saving_pct:.0f}%" if metrics.path == "warm" else "-"
            lines.append(
                f"{row.scenario:<10} {metrics.path:<8} {metrics.steps:>5} "
                f"{metrics.tokens_estimate:>7} {metrics.elapsed_ms:>8.1f} {saving:>7}"
            )
    if rows:
        avg = sum(r.token_saving_pct for r in rows) / len(rows)
        lines.append("-" * 52)
        lines.append(f"average warm token saving: {avg:.0f}%")
    return "\n".join(lines)
