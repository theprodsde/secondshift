"""Deterministic fault scenarios for the demo.

Three acts, same symptoms:
  A (cold)    — connection-pool exhaustion after a config change.
  B (warm)    — the identical fault returns in the identical environment.
  C (refused) — same symptoms, but the environment drifted and the real
                cause is different. The remembered fix would be wrong.
"""

from __future__ import annotations

from .models import Environment, Incident

BASE_ENV = Environment(
    service_versions={"checkout": "1.4.2", "payments": "2.0.1", "db-proxy": "0.9.7"},
    config={"pool_size": "20", "pool_timeout_ms": "30000"},
)

DRIFTED_ENV = Environment(
    service_versions={"checkout": "1.4.2", "payments": "2.1.0", "db-proxy": "0.9.7"},
    config={"pool_size": "50", "pool_timeout_ms": "30000"},
)

SYMPTOMS = (
    "checkout p99 latency > 4s",
    "db-proxy connection wait queue growing",
    "payments timeouts rising",
)


def scenario_a() -> Incident:
    return Incident(
        id="INC-A",
        service="checkout",
        symptoms=SYMPTOMS,
        environment=BASE_ENV,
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
        root_cause="payments 2.1.0 leaks connections on retry; pool drains over ~20 min",
        verified_fix="disable payments retry-on-timeout and roll back to 2.0.1",
    )
