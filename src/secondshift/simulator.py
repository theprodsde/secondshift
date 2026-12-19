"""Deterministic fault scenarios over a small service topology.

Topology (see faultgraph.TOPOLOGY):
  checkout -> payments, inventory, db-proxy
  payments -> db-proxy; inventory -> db-proxy; notifications -> payments

Demo acts, same symptoms:
  A (cold)    — connection-pool exhaustion after a config change.
  B (warm)    — the identical fault returns in the identical environment.
  C (refused) — same symptoms, but the environment drifted and the real
                cause is different. The remembered fix would be wrong.

Benchmark scenarios add four more faults (inventory lock contention,
inventory cache stampede, notifications provider outage, DB slow query)
plus a drifted variant of the slow-query fault. Every scenario carries
simulated telemetry: the evidence the Investigator tests hypotheses
against. Ground truth (root_cause / verified_fix) stays simulator-only.
"""

from __future__ import annotations

from .models import Environment, Incident

BASE_ENV = Environment(
    service_versions={
        "checkout": "1.4.2",
        "payments": "2.0.1",
        "inventory": "3.2.0",
        "notifications": "1.9.4",
        "db-proxy": "0.9.7",
    },
    config={"pool_size": "20", "pool_timeout_ms": "30000", "cache_ttl_s": "300"},
)

DRIFTED_ENV = Environment(
    service_versions={
        "checkout": "1.4.2",
        "payments": "2.1.0",
        "inventory": "3.2.0",
        "notifications": "1.9.4",
        "db-proxy": "0.9.7",
    },
    config={"pool_size": "50", "pool_timeout_ms": "30000", "cache_ttl_s": "300"},
)

SYMPTOMS = (
    "checkout p99 latency > 4s",
    "db-proxy connection wait queue growing",
    "payments timeouts rising",
)

# Healthy-ish baseline; each scenario overrides the signals its fault moves.
BASE_TELEMETRY: dict[str, float] = {
    "pool_wait_queue": 0,
    "pool_utilization_pct": 55,
    "db_cpu_pct": 40,
    "db_slow_queries_per_min": 2,
    "payments_retry_rate_pct": 1,
    "open_connections_trend_per_min": 0,
    "payments_p99_ms": 450,
    "inventory_lock_wait_ms": 20,
    "inventory_update_rate_per_min": 300,
    "inventory_cache_hit_pct": 92,
    "inventory_origin_qps": 120,
    "notif_queue_depth": 40,
    "notif_provider_5xx_pct": 0,
    "notif_worker_cpu_pct": 35,
}


def _telemetry(**overrides: float) -> dict[str, float]:
    return {**BASE_TELEMETRY, **overrides}


def scenario_a() -> Incident:
    return Incident(
        id="INC-A",
        service="checkout",
        symptoms=SYMPTOMS,
        environment=BASE_ENV,
        telemetry=_telemetry(pool_wait_queue=42, pool_utilization_pct=99, db_cpu_pct=48),
        root_cause="pool_size=20 too small for peak concurrency after config change",
        verified_fix="raise pool_size to 50 and add pool saturation alert",
    )


def scenario_b() -> Incident:
    """Same fault, same environment — memory should make this fast."""
    incident = scenario_a()
    return Incident(
        id="INC-B",
        service=incident.service,
        symptoms=incident.symptoms,
        environment=incident.environment,
        telemetry=dict(incident.telemetry),
        root_cause=incident.root_cause,
        verified_fix=incident.verified_fix,
    )


def scenario_c() -> Incident:
    """Same symptoms, drifted environment, different cause — gate must refuse."""
    return Incident(
        id="INC-C",
        service="checkout",
        symptoms=SYMPTOMS,
        environment=DRIFTED_ENV,
        telemetry=_telemetry(
            pool_wait_queue=38,
            pool_utilization_pct=97,
            db_cpu_pct=52,
            payments_retry_rate_pct=34,
            open_connections_trend_per_min=12,
        ),
        root_cause="payments 2.1.0 leaks connections on retry; pool drains over ~20 min",
        verified_fix="disable payments retry-on-timeout and roll back to 2.0.1",
    )


def scenario_inventory_lock() -> Incident:
    return Incident(
        id="INC-D",
        service="checkout",
        symptoms=(
            "checkout latency rising on flash-sale items",
            "inventory stock checks timing out",
            "checkout error rate climbing",
        ),
        environment=BASE_ENV,
        telemetry=_telemetry(
            inventory_lock_wait_ms=2400,
            inventory_update_rate_per_min=5200,
            db_cpu_pct=61,
        ),
        root_cause="flash-sale SKU row lock contention serializes inventory updates",
        verified_fix="shard hot-SKU stock counters and batch inventory decrements",
    )


def scenario_cache_stampede() -> Incident:
    return Incident(
        id="INC-E",
        service="checkout",
        symptoms=(
            "checkout latency spiking on catalogue pages",
            "inventory cache hit rate collapsed",
            "inventory origin overloaded",
        ),
        environment=BASE_ENV,
        telemetry=_telemetry(
            inventory_cache_hit_pct=18,
            inventory_origin_qps=2400,
            inventory_lock_wait_ms=60,
        ),
        root_cause="popular catalogue cache entries expired together; stampede hit inventory origin",
        verified_fix="add cache TTL jitter and request coalescing for catalogue reads",
    )


def scenario_notifications_outage() -> Incident:
    return Incident(
        id="INC-F",
        service="notifications",
        symptoms=(
            "notifications queue depth growing",
            "email delivery delayed > 30 min",
            "sms notifications failing",
        ),
        environment=BASE_ENV,
        telemetry=_telemetry(
            notif_queue_depth=48000,
            notif_provider_5xx_pct=87,
            notif_worker_cpu_pct=41,
        ),
        root_cause="email provider regional outage; notification queue backing up",
        verified_fix="fail over to secondary email provider and drain queue with rate limit",
    )


def scenario_db_slow_query() -> Incident:
    return Incident(
        id="INC-G",
        service="payments",
        symptoms=(
            "payments latency rising",
            "payments timeouts rising",
            "ledger reads slow",
        ),
        environment=BASE_ENV,
        telemetry=_telemetry(
            db_cpu_pct=96,
            db_slow_queries_per_min=140,
            pool_utilization_pct=72,
            payments_p99_ms=3800,
        ),
        root_cause="missing index on payments.ledger(account_id, created_at); seq scans under load",
        verified_fix="add index idx_ledger_account_created and backfill during low traffic",
    )


def scenario_db_slow_query_drifted() -> Incident:
    """Slow-query symptoms again, but cache_ttl_s drifted and the real fault
    is a cache stampede seen from checkout — a remembered DB fix must not
    be replayed blind. Used by the benchmark's refused row."""
    env = Environment(
        service_versions=dict(BASE_ENV.service_versions),
        config={**BASE_ENV.config, "cache_ttl_s": "60"},
    )
    return Incident(
        id="INC-H",
        service="checkout",
        symptoms=scenario_cache_stampede().symptoms,
        environment=env,
        telemetry=dict(scenario_cache_stampede().telemetry),
        root_cause=scenario_cache_stampede().root_cause,
        verified_fix=scenario_cache_stampede().verified_fix,
    )


def benchmark_scenarios() -> list[Incident]:
    """Distinct faults for cold->warm benchmarking (demo acts excluded)."""
    return [
        scenario_a(),
        scenario_inventory_lock(),
        scenario_cache_stampede(),
        scenario_notifications_outage(),
        scenario_db_slow_query(),
        scenario_c(),
    ]


def all_scenarios() -> list[Incident]:
    return [
        scenario_a(),
        scenario_b(),
        scenario_c(),
        scenario_inventory_lock(),
        scenario_cache_stampede(),
        scenario_notifications_outage(),
        scenario_db_slow_query(),
        scenario_db_slow_query_drifted(),
    ]
