"""MemoryRecord <-> Meko memory text + metadata.

The human-readable text is what semantic search matches on; the structured
record rides in metadata so recall reconstructs it exactly, including the
environment fingerprint the verification gate needs.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from .models import Environment, MemoryRecord

KIND = "secondshift.incident.v1"

logger = logging.getLogger(__name__)


def record_to_text(record: MemoryRecord) -> str:
    return (
        f"Incident {record.incident_id} on {record.service}. "
        f"Symptoms: {'; '.join(record.symptoms)}. "
        f"Root cause: {record.root_cause}. "
        f"Verified fix: {record.verified_fix}."
    )


def record_to_metadata(record: MemoryRecord) -> dict[str, Any]:
    return {
        "kind": KIND,
        "record": {
            "incident_id": record.incident_id,
            "service": record.service,
            "symptoms": list(record.symptoms),
            "root_cause": record.root_cause,
            "verified_fix": record.verified_fix,
            "dead_ends": record.dead_ends,
            "trace": record.trace,
            "recorded_at": record.recorded_at,
            "environment": (
                {
                    "service_versions": record.environment.service_versions,
                    "config": record.environment.config,
                }
                if record.environment
                else None
            ),
        },
    }


def _str_field(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key, "")
    return value if isinstance(value, str) else None


def _str_list(data: dict[str, Any], key: str) -> list[str] | None:
    value = data.get(key, [])
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    return None


def _environment(raw: Any) -> Environment | None | bool:
    """Environment, None for absent, False for malformed."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        return False
    versions, config = raw.get("service_versions", {}), raw.get("config", {})
    if not all(
        isinstance(m, dict) and all(isinstance(k, str) and isinstance(v, str)
                                     for k, v in m.items())
        for m in (versions, config)
    ):
        return False
    return Environment(service_versions=dict(versions), config=dict(config))


def record_from_metadata(metadata: Any) -> MemoryRecord | None:
    """Reconstruct a record, or None if the payload is not one of ours.

    Metadata comes back from an external store, so every field is
    validated at this boundary (clean-code): a malformed payload is
    skipped with a warning, never half-parsed into a record whose
    symptoms are the characters of a string or whose age is "yesterday"
    — the gate would then decide on garbage.
    """
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except json.JSONDecodeError:
            return None
    if not isinstance(metadata, dict) or metadata.get("kind") != KIND:
        return None
    data = metadata.get("record")
    if not isinstance(data, dict):
        logger.warning("skipping memory with malformed record payload")
        return None
    fields = {
        key: _str_field(data, key)
        for key in ("incident_id", "service", "root_cause", "verified_fix")
    }
    symptoms = _str_list(data, "symptoms")
    dead_ends = _str_list(data, "dead_ends")
    trace = _str_list(data, "trace")
    recorded_at = data.get("recorded_at")
    environment = _environment(data.get("environment"))
    if (
        any(v is None for v in fields.values())
        or symptoms is None or dead_ends is None or trace is None
        or environment is False
        or not (recorded_at is None or isinstance(recorded_at, (int, float)))
    ):
        logger.warning(
            "skipping memory %r with malformed fields", data.get("incident_id")
        )
        return None
    return MemoryRecord(
        incident_id=fields["incident_id"] or "",
        service=fields["service"] or "",
        symptoms=tuple(symptoms),
        root_cause=fields["root_cause"] or "",
        verified_fix=fields["verified_fix"] or "",
        dead_ends=dead_ends,
        trace=trace,
        recorded_at=float(recorded_at) if recorded_at is not None else None,
        environment=environment if isinstance(environment, Environment) else None,
    )
