"""Shared memory: one store every agent reads and writes.

The submitted build backs this with a Meko datapack (one MCP/REST endpoint).
The in-memory implementation keeps local development and the demo unblocked
behind the identical interface.
"""

from __future__ import annotations

import os
from typing import Protocol

from .models import Incident, MemoryRecord


class MemoryStore(Protocol):
    def save(self, record: MemoryRecord) -> None: ...

    def search(self, incident: Incident) -> list[MemoryRecord]:
        """Records whose symptoms overlap the incident, best overlap first."""
        ...


def _overlap(a: tuple[str, ...], b: tuple[str, ...]) -> float:
    if not a or not b:
        return 0.0
    return len(set(a) & set(b)) / len(set(a) | set(b))


class InMemoryStore:
    """Local stand-in with the same contract as the Meko-backed store."""

    def __init__(self) -> None:
        self._records: list[MemoryRecord] = []

    def save(self, record: MemoryRecord) -> None:
        self._records.append(record)

    def search(self, incident: Incident) -> list[MemoryRecord]:
        scored = [
            (_overlap(incident.symptoms, r.symptoms), r)
            for r in self._records
            if r.service == incident.service
        ]
        return [r for score, r in sorted(scored, key=lambda p: -p[0]) if score > 0]


class MekoStore:
    """Meko datapack-backed store. Wired up after ContextCon registration.

    Configuration comes from the environment (see .env.example):
    MEKO_ENDPOINT, MEKO_DATAPACK_ID, MEKO_API_KEY. The client calls land
    here once access is granted; until then this fails loudly rather than
    silently falling back, so a demo can never fake the shared-memory claim.
    """

    def __init__(self) -> None:
        self.endpoint = os.environ.get("MEKO_ENDPOINT", "")
        self.datapack_id = os.environ.get("MEKO_DATAPACK_ID", "")
        self.api_key = os.environ.get("MEKO_API_KEY", "")
        if not (self.endpoint and self.datapack_id and self.api_key):
            raise RuntimeError(
                "Meko is not configured: set MEKO_ENDPOINT, MEKO_DATAPACK_ID "
                "and MEKO_API_KEY (see .env.example), or use InMemoryStore "
                "for local development."
            )

    def save(self, record: MemoryRecord) -> None:
        raise NotImplementedError("Meko client lands in the setup spike (19-21 Dec).")

    def search(self, incident: Incident) -> list[MemoryRecord]:
        raise NotImplementedError("Meko client lands in the setup spike (19-21 Dec).")
