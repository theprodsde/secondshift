"""Service topology and the hypothesis catalog the Investigator walks.

The Investigator never reads an incident's ground truth. It generates
hypotheses for every service reachable from the alerting service, orders
them by symptom relevance, and tests each against simulated telemetry.
A hypothesis survives only if its signals actually support it; the rest
become honest dead ends with the signal values that ruled them out.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

# service -> services it depends on (calls into)
TOPOLOGY: dict[str, tuple[str, ...]] = {
    "checkout": ("payments", "inventory", "db-proxy"),
    "payments": ("db-proxy",),
    "inventory": ("db-proxy",),
    "notifications": ("payments",),
    "db-proxy": (),
}


def reachable_services(service: str) -> list[str]:
    """Alerting service first, then its transitive dependencies (BFS)."""
    seen: list[str] = []
    queue: deque[str] = deque([service])
    while queue:
        current = queue.popleft()
        if current in seen:
            continue
        seen.append(current)
        queue.extend(TOPOLOGY.get(current, ()))
    return seen


@dataclass(frozen=True)
class SignalCheck:
    """One telemetry expectation: `signal` must compare true against value."""

    signal: str
    op: str  # ">=" or "<="
    value: float
    why: str

    def __post_init__(self) -> None:
        # An unknown op must fail at catalog definition time, not silently
        # evaluate as "<=" during an incident.
        if self.op not in (">=", "<="):
            raise ValueError(f"SignalCheck op must be '>=' or '<=', got {self.op!r}")

    def evaluate(self, telemetry: dict[str, float]) -> tuple[bool, str]:
        actual = telemetry.get(self.signal)
        if actual is None:
            return False, f"{self.signal} not reported"
        ok = actual >= self.value if self.op == ">=" else actual <= self.value
        return ok, f"{self.signal}={actual:g} (expected {self.op} {self.value:g}; {self.why})"


@dataclass(frozen=True)
class Hypothesis:
    id: str
    service: str
    title: str
    keywords: tuple[str, ...]  # symptom words that raise its priority
    checks: tuple[SignalCheck, ...]
    root_cause: str
    verified_fix: str

    def relevance(self, symptoms: tuple[str, ...]) -> int:
        text = " ".join(symptoms).lower()
        return sum(1 for word in self.keywords if word in text)

    def test(self, telemetry: dict[str, float]) -> tuple[int, list[str]]:
        """Returns (checks passed, evidence lines)."""
        evidence = []
        passed = 0
        for check in self.checks:
            ok, line = check.evaluate(telemetry)
            passed += ok
            evidence.append(("supports: " if ok else "against: ") + line)
        return passed, evidence


HYPOTHESES: tuple[Hypothesis, ...] = (
    Hypothesis(
        id="pool-exhaustion",
        service="db-proxy",
        title="connection pool exhausted",
        keywords=("connection", "wait queue", "latency", "timeouts"),
        checks=(
            SignalCheck("pool_wait_queue", ">=", 10, "callers queueing for connections"),
            SignalCheck("pool_utilization_pct", ">=", 95, "pool saturated"),
            SignalCheck("db_cpu_pct", "<=", 70, "database itself is not the bottleneck"),
            SignalCheck("open_connections_trend_per_min", "<=", 2, "pool drained by demand, not a leak"),
        ),
        root_cause="pool_size=20 too small for peak concurrency after config change",
        verified_fix="raise pool_size to 50 and add pool saturation alert",
    ),
    Hypothesis(
        id="connection-leak",
        service="payments",
        title="connection leak on retry",
        keywords=("connection", "wait queue", "timeouts", "latency"),
        checks=(
            SignalCheck("pool_wait_queue", ">=", 10, "callers queueing for connections"),
            SignalCheck("payments_retry_rate_pct", ">=", 15, "retries churning connections"),
            SignalCheck("open_connections_trend_per_min", ">=", 5, "connections leak, never returned"),
        ),
        root_cause="payments 2.1.0 leaks connections on retry; pool drains over ~20 min",
        verified_fix="disable payments retry-on-timeout and roll back to 2.0.1",
    ),
    Hypothesis(
        id="db-slow-query",
        service="db-proxy",
        title="slow query saturating the database",
        keywords=("latency", "timeouts", "slow"),
        checks=(
            SignalCheck("db_cpu_pct", ">=", 85, "database CPU saturated"),
            SignalCheck("db_slow_queries_per_min", ">=", 30, "slow queries piling up"),
            SignalCheck("pool_utilization_pct", "<=", 90, "pool has headroom; DB is the limit"),
        ),
        root_cause="missing index on payments.ledger(account_id, created_at); seq scans under load",
        verified_fix="add index idx_ledger_account_created and backfill during low traffic",
    ),
    Hypothesis(
        id="inventory-lock-contention",
        service="inventory",
        title="row-lock contention on stock updates",
        keywords=("inventory", "stock", "latency", "checkout"),
        checks=(
            SignalCheck("inventory_lock_wait_ms", ">=", 500, "stock rows locked"),
            SignalCheck("inventory_update_rate_per_min", ">=", 1000, "hot SKU update storm"),
            SignalCheck("db_cpu_pct", "<=", 70, "database itself is not the bottleneck"),
        ),
        root_cause="flash-sale SKU row lock contention serializes inventory updates",
        verified_fix="shard hot-SKU stock counters and batch inventory decrements",
    ),
    Hypothesis(
        id="inventory-cache-stampede",
        service="inventory",
        title="cache stampede after TTL expiry",
        keywords=("inventory", "cache", "latency", "checkout"),
        checks=(
            SignalCheck("inventory_cache_hit_pct", "<=", 40, "cache misses flooding origin"),
            SignalCheck("inventory_origin_qps", ">=", 800, "origin overloaded by stampede"),
            SignalCheck("inventory_lock_wait_ms", "<=", 200, "not lock contention"),
        ),
        root_cause="popular catalogue cache entries expired together; stampede hit inventory origin",
        verified_fix="add cache TTL jitter and request coalescing for catalogue reads",
    ),
    Hypothesis(
        id="notifications-provider-outage",
        service="notifications",
        title="downstream provider outage backing up the queue",
        keywords=("notifications", "queue", "email", "sms"),
        checks=(
            SignalCheck("notif_queue_depth", ">=", 5000, "queue backing up"),
            SignalCheck("notif_provider_5xx_pct", ">=", 50, "provider erroring"),
            SignalCheck("notif_worker_cpu_pct", "<=", 70, "workers healthy, provider is not"),
        ),
        root_cause="email provider regional outage; notification queue backing up",
        verified_fix="fail over to secondary email provider and drain queue with rate limit",
    ),
    Hypothesis(
        id="payments-downstream-slow",
        service="payments",
        title="payments downstream latency",
        keywords=("payments", "timeouts", "latency"),
        checks=(
            SignalCheck("payments_p99_ms", ">=", 3000, "payments itself slow"),
            SignalCheck("pool_wait_queue", "<=", 5, "not a connection problem"),
            SignalCheck("db_cpu_pct", "<=", 70, "database itself is not the bottleneck"),
        ),
        root_cause="payments p99 latency from downstream bank API degradation",
        verified_fix="tighten payments timeout budget and circuit-break the bank API",
    ),
)


def hypotheses_for(service: str, symptoms: tuple[str, ...]) -> list[Hypothesis]:
    """Catalog hypotheses on reachable services, most symptom-relevant first."""
    reachable = set(reachable_services(service))
    candidates = [h for h in HYPOTHESES if h.service in reachable]
    return sorted(candidates, key=lambda h: -h.relevance(symptoms))
