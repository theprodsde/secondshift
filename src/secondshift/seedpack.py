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
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .memory import MemoryStore
from .models import MemoryRecord

DEFAULT_SEEDPACK = Path("data/seedpack/postmortems.json")

logger = logging.getLogger(__name__)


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


_REQUIRED_STR_FIELDS = (
    "id", "title", "org", "category", "service",
    "root_cause", "fix", "source_url", "license_note",
)


def _parse_entry(raw: Any, path: Path) -> SeedEntry:
    """One entry, validated; errors name the entry so the file is fixable."""
    if not isinstance(raw, dict):
        raise ValueError(  # noqa: TRY004 - malformed file content, not a bad argument type
            f"seedpack entry in {path} is not an object: {raw!r:.80}"
        )
    entry_id = raw.get("id", "<missing id>")
    for key in _REQUIRED_STR_FIELDS:
        if not isinstance(raw.get(key), str) or not raw[key]:
            raise ValueError(
                f"seedpack entry {entry_id!r} in {path}: "
                f"field {key!r} must be a non-empty string"
            )
    symptoms = raw.get("symptoms")
    if not (isinstance(symptoms, list) and symptoms
            and all(isinstance(s, str) for s in symptoms)):
        raise ValueError(
            f"seedpack entry {entry_id!r} in {path}: "
            "'symptoms' must be a non-empty list of strings"
        )
    try:
        year = int(raw["year"])
    except (KeyError, TypeError, ValueError):
        raise ValueError(
            f"seedpack entry {entry_id!r} in {path}: 'year' must be an integer"
        ) from None
    return SeedEntry(
        id=raw["id"], title=raw["title"], org=raw["org"], year=year,
        category=raw["category"], service=raw["service"],
        symptoms=tuple(symptoms), root_cause=raw["root_cause"],
        fix=raw["fix"], source_url=raw["source_url"],
        license_note=raw["license_note"],
    )


def load_seedpack(path: Path | None = None) -> list[SeedEntry]:
    path = path or DEFAULT_SEEDPACK
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(
            f"seedpack not found at {path}; run from the repo root or "
            "pass --path"
        ) from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"seedpack at {path} is not valid JSON: {exc}") from exc
    if not isinstance(doc, dict) or doc.get("schema") != "secondshift.seedpack.v1":
        raise ValueError(f"unsupported seedpack schema in {path}")
    if not isinstance(doc.get("entries"), list):
        raise ValueError(f"seedpack in {path} has no 'entries' list")  # noqa: TRY004
    entries = []
    seen: set[str] = set()
    for raw in doc["entries"]:
        entry = _parse_entry(raw, path)
        if entry.id in seen:
            raise ValueError(f"duplicate seedpack id: {entry.id}")
        seen.add(entry.id)
        entries.append(entry)
    logger.info("loaded %d seedpack entries from %s", len(entries), path)
    return entries


def seed_store(store: MemoryStore, path: Path | None = None) -> int:
    """Save every seed entry through the store interface; returns count."""
    entries = load_seedpack(path)
    for entry in entries:
        store.save(entry.to_record())
    return len(entries)
