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

    @property
    def fingerprint(self) -> str:
        payload = json.dumps(
            {"versions": self.service_versions, "config": self.config},
            sort_keys=True,
        )
        return hashlib.sha256(payload.encode()).hexdigest()[:16]

    def drift_from(self, other: "Environment") -> list[str]:
        """Human-readable differences between this environment and `other`."""
        drift: list[str] = []
        for name in sorted(set(self.service_versions) | set(other.service_versions)):
            mine = self.service_versions.get(name, "<absent>")
            theirs = other.service_versions.get(name, "<absent>")
            if mine != theirs:
                drift.append(f"{name} version {theirs} -> {mine}")
        for key in sorted(set(self.config) | set(other.config)):
            mine = self.config.get(key, "<absent>")
            theirs = other.config.get(key, "<absent>")
            if mine != theirs:
                drift.append(f"config {key} {theirs} -> {mine}")
        return drift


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
