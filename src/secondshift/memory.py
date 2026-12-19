"""Shared memory: one store every agent reads and writes.

The submitted build backs this with a Meko datapack (one MCP/REST endpoint).
The in-memory implementation keeps local development and the demo unblocked
behind the identical interface.
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Protocol

from .models import Incident, MemoryRecord, symptom_overlap

if TYPE_CHECKING:
    from .meko import MekoClient

logger = logging.getLogger(__name__)


class MemoryStore(Protocol):
    def save(self, record: MemoryRecord) -> None: ...

    def search(self, incident: Incident) -> list[MemoryRecord]:
        """Records whose symptoms overlap the incident, best overlap first."""
        ...


class InMemoryStore:
    """Local stand-in with the same contract as the Meko-backed store."""

    def __init__(self) -> None:
        self._records: list[MemoryRecord] = []

    def save(self, record: MemoryRecord) -> None:
        self._records.append(record)

    def search(self, incident: Incident) -> list[MemoryRecord]:
        scored = [
            (symptom_overlap(incident.symptoms, r.symptoms), r)
            for r in self._records
            if r.service == incident.service
        ]
        return [r for score, r in sorted(scored, key=lambda p: -p[0]) if score > 0]


class MekoStore:
    """Meko datapack-backed store, via the MCP client in meko.py.

    Configuration comes from the environment (see .env.example):
    MEKO_ENDPOINT (the MCP URL) is required; MEKO_API_KEY is required for
    Meko Cloud and a local Meko takes its client token (`meko token`) the
    same way; MEKO_DATAPACK_ID may be blank
    to use the default datapack. Each agent role writes and searches under
    its own agent_id, so shared recall across agents is the real thing —
    and this fails loudly when unconfigured rather than silently falling
    back, so a demo can never fake the shared-memory claim.
    """

    def __init__(self, client: MekoClient | None = None, agent_id: str = "secondshift") -> None:
        if client is None:
            from .meko import MekoClient

            endpoint = os.environ.get("MEKO_ENDPOINT", "")
            if not endpoint:
                raise RuntimeError(
                    "Meko is not configured: set MEKO_ENDPOINT to the MCP URL "
                    "(and MEKO_API_KEY for Meko Cloud; see .env.example), or "
                    "use InMemoryStore for local development."
                )
            client = MekoClient(
                endpoint=endpoint,
                api_key=os.environ.get("MEKO_API_KEY", ""),
                datapack_id=os.environ.get("MEKO_DATAPACK_ID", ""),
            )
        self.client = client
        self.agent_id = agent_id
        self._conversation_id: str | None = None

    def conversation_id(self) -> str:
        """This agent's Meko conversation, created lazily once.

        Every memory call must carry a conversation_id Meko issued, so
        the first save/search creates it; the stable session_id means a
        later process for the same agent reconnects to it.
        """
        if self._conversation_id is None:
            self._conversation_id = self.client.create_conversation(
                agent_id=self.agent_id,
                session_id=f"secondshift:{self.agent_id}",
                title=f"SecondShift {self.agent_id}",
            )
        return self._conversation_id

    def with_agent(self, agent_id: str) -> MekoStore:
        """Same datapack, different agent identity."""
        return MekoStore(client=self.client, agent_id=agent_id)

    def save(self, record: MemoryRecord) -> None:
        from .serialization import record_to_metadata, record_to_text

        self.client.add_memory(
            record_to_text(record),
            agent_id=self.agent_id,
            conversation_id=self.conversation_id(),
            metadata=record_to_metadata(record),
        )

    def search(self, incident: Incident) -> list[MemoryRecord]:
        from .serialization import record_from_metadata

        query = f"{incident.service} incident: {'; '.join(incident.symptoms)}"
        hits = self.client.search_memories(
            query,
            agent_id=self.agent_id,
            conversation_id=self.conversation_id(),
        )
        records = []
        seen: set[str] = set()
        for hit in hits:
            if not isinstance(hit, dict):
                logger.warning("skipping non-object memory hit: %r", hit)
                continue
            record = record_from_metadata(hit.get("metadata"))
            if (
                record is not None
                and record.service == incident.service
                and record.incident_id not in seen
            ):
                seen.add(record.incident_id)
                records.append(record)
        records.sort(key=lambda r: -symptom_overlap(incident.symptoms, r.symptoms))
        logger.debug(
            "memory search for %s as %s: %d hits, %d usable records",
            incident.id, self.agent_id, len(hits), len(records),
        )
        return records
