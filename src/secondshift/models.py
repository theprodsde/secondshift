"""Core data model for SecondShift.

Kept deliberately small and dependency-free: these types are the contract
between the simulator, the agents, the memory store, and the gate.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum


@dataclass(frozen=True)
class Environment:
    """Fingerprint of the world an incident happened in.

    The verification gate compares fingerprints before reusing a fix:
    same symptoms in a drifted environment are not the same incident.
    """

    service_versions: dict[str, str]
    config: dict[str, str]

    def __post_init__(self) -> None:
        # Frozen dataclass, mutable dicts: copy so a caller mutating its
        # dict later cannot silently change a fingerprint already gated on.
        object.__setattr__(self, "service_versions", dict(self.service_versions))
        object.__setattr__(self, "config", dict(self.config))

    @property
    def fingerprint(self) -> str:
        payload = json.dumps(
            {"versions": self.service_versions, "config": self.config},
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def drift_items(self, other: Environment) -> list[DriftItem]:
        """Structured differences between this environment and `other`.

        The gate classifies each item (kind, relatedness, absence) instead
        of parsing strings, so partial drift gets partial credit.
        """
        items: list[DriftItem] = []
        for name in sorted(set(self.service_versions) | set(other.service_versions)):
            mine = self.service_versions.get(name)
            theirs = other.service_versions.get(name)
            if mine != theirs:
                items.append(DriftItem("version", name, theirs, mine))
        for key in sorted(set(self.config) | set(other.config)):
            mine = self.config.get(key)
            theirs = other.config.get(key)
            if mine != theirs:
                items.append(DriftItem("config", key, theirs, mine))
        return items

    def drift_from(self, other: Environment) -> list[str]:
        """Human-readable differences between this environment and `other`."""
        return [str(item) for item in self.drift_items(other)]


@dataclass(frozen=True)
class DriftItem:
    """One environment difference: a service version or a config value."""

    kind: str  # "version" | "config"
    name: str
    remembered: str | None  # None = absent in the remembered environment
    current: str | None     # None = absent now

    @property
    def absent(self) -> bool:
        return self.remembered is None or self.current is None

    def __str__(self) -> str:
        old = self.remembered if self.remembered is not None else "<absent>"
        new = self.current if self.current is not None else "<absent>"
        if self.kind == "config":
            return f"config {self.name} {old} -> {new}"
        return f"{self.name} version {old} -> {new}"


@dataclass(frozen=True)
class Incident:
    id: str
    service: str
    symptoms: tuple[str, ...]
    environment: Environment
    # Simulated telemetry the Investigator may observe. This is evidence,
    # not ground truth: hypotheses are tested against these signals.
    telemetry: dict[str, float] = field(default_factory=dict)
    # Ground truth, known to the simulator only. Agents must earn this.
    root_cause: str = ""
    verified_fix: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "telemetry", dict(self.telemetry))


def symptom_overlap(a: tuple[str, ...], b: tuple[str, ...]) -> float:
    """Jaccard overlap of symptom sets; the one definition every layer uses.

    Lives in models (not gate) so memory search and triage can rank by
    the same measure the gate decides with, without import cycles.
    """
    if not a or not b:
        return 0.0
    return len(set(a) & set(b)) / len(set(a) | set(b))


@dataclass
class MemoryRecord:
    """One resolved incident, as stored in shared memory (the datapack)."""

    incident_id: str
    service: str
    symptoms: tuple[str, ...]
    root_cause: str
    verified_fix: str
    dead_ends: list[str] = field(default_factory=list)
    environment: Environment | None = None
    trace: list[str] = field(default_factory=list)
    # Epoch seconds when the resolution was recorded, if known. The gate
    # downgrades stale memories; None means "age unknown", not "fresh".
    recorded_at: float | None = None


class GateOutcome(Enum):
    REPLAY = "replay"    # Same incident, same environment: apply the fix.
    RESTORE = "restore"  # Known fix, minor drift: apply with adjustments.
    VERIFY = "verify"    # Plausible match: check before applying.
    NONE = "none"        # Do not reuse. Investigate fresh.


@dataclass(frozen=True)
class GateDecision:
    outcome: GateOutcome
    score: float  # 0..1, explainable — see reasons
    reasons: tuple[str, ...]


@dataclass
class RunMetrics:
    """Measured cost of one incident run, for the cold/warm comparison."""

    incident_id: str
    path: str  # "cold" | "warm" | "refused"
    steps: int = 0
    tokens_estimate: int = 0
    elapsed_ms: float = 0.0

    def record_step(self, tokens: int) -> None:
        self.steps += 1
        self.tokens_estimate += tokens
