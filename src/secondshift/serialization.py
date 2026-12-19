"""MemoryRecord <-> Meko memory text + metadata.

The human-readable text is what semantic search matches on; the structured
record rides in metadata so recall reconstructs it exactly, including the
environment fingerprint the verification gate needs.
"""

from __future__ import annotations

import json
from typing import Any

from .models import Environment, MemoryRecord

KIND = "secondshift.incident.v1"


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


def record_from_metadata(metadata: Any) -> MemoryRecord | None:
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except json.JSONDecodeError:
            return None
    if not isinstance(metadata, dict) or metadata.get("kind") != KIND:
        return None
    data = metadata.get("record", {})
    env = data.get("environment")
    return MemoryRecord(
        incident_id=data.get("incident_id", ""),
        service=data.get("service", ""),
        symptoms=tuple(data.get("symptoms", [])),
        root_cause=data.get("root_cause", ""),
        verified_fix=data.get("verified_fix", ""),
        dead_ends=list(data.get("dead_ends", [])),
        trace=list(data.get("trace", [])),
        recorded_at=data.get("recorded_at"),
        environment=(
            Environment(
                service_versions=dict(env.get("service_versions", {})),
                config=dict(env.get("config", {})),
            )
            if env
            else None
        ),
    )
