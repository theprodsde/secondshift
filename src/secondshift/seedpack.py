"""Postmortem seed pack: real incident history in shared memory.

``data/seedpack/postmortems.json`` holds curated summaries of real
public postmortems (own words, source URL + attribution per entry;
index: danluu/post-mortems). Seeding converts each entry to a
MemoryRecord and saves it through the normal store interface, so the
same pack lands in the in-memory store locally or in the Meko
datapack for the submitted build.

Historical incidents deliberately carry **no environment
fingerprint** and no recorded_at: they happened in someone else's
world, years ago. The verification gate therefore caps any reuse at
``verify`` — seeded memory can inform triage and investigation, but
the gate will not blindly replay a foreign fix. That is the product
working as designed, not a limitation to paper over.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .memory import MemoryStore
from .models import MemoryRecord

DEFAULT_SEEDPACK = Path("data/seedpack/postmortems.json")


@dataclass(frozen=True)
class SeedEntry:
    id: str
    title: str
    org: str
    year: int
    category: str
    service: str
    symptoms: tuple[str, ...]
    root_cause: str
    fix: str
    source_url: str
    license_note: str

    def to_record(self) -> MemoryRecord:
        return MemoryRecord(
            incident_id=self.id,
            service=self.service,
            symptoms=self.symptoms,
            root_cause=self.root_cause,
            verified_fix=self.fix,
            dead_ends=[],
            environment=None,  # foreign, historical: gate caps at verify
            trace=[
                f"seeded postmortem: {self.title} ({self.org}, {self.year})",
                f"category: {self.category}",
                f"source: {self.source_url}",
                self.license_note,
            ],
            recorded_at=None,
        )


def load_seedpack(path: Path | None = None) -> list[SeedEntry]:
    path = path or DEFAULT_SEEDPACK
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if doc.get("schema") != "secondshift.seedpack.v1":
        raise ValueError(f"unsupported seedpack schema in {path}")
    entries = []
    seen: set[str] = set()
    for raw in doc["entries"]:
        entry = SeedEntry(
            id=raw["id"],
            title=raw["title"],
            org=raw["org"],
            year=int(raw["year"]),
            category=raw["category"],
            service=raw["service"],
            symptoms=tuple(raw["symptoms"]),
            root_cause=raw["root_cause"],
            fix=raw["fix"],
            source_url=raw["source_url"],
            license_note=raw["license_note"],
        )
        if entry.id in seen:
            raise ValueError(f"duplicate seedpack id: {entry.id}")
        seen.add(entry.id)
        entries.append(entry)
    return entries


def seed_store(store: MemoryStore, path: Path | None = None) -> int:
    """Save every seed entry through the store interface; returns count."""
    entries = load_seedpack(path)
    for entry in entries:
        store.save(entry.to_record())
    return len(entries)
