"""RCAEval adapter: validate the Investigator on real labeled telemetry.

RCAEval (MIT, arXiv:2412.17015) injects faults into microservice
systems and records metrics/logs/traces with a known root-cause service
and fault type. We use the RE2-OB subset: Online Boutique, 90 cases,
5 root-cause services x 6 fault types x 3 repetitions, metrics only
(~14 MB; logs/traces skipped). Download with
``scripts/download_rcaeval.py``; data is gitignored, never committed.

How a case becomes a SecondShift incident:

- The case directory name carries the label
  (``re2ob_<service>_<fault>_<rep>``). The label is parsed by the
  scorer only — the incident/telemetry handed to the investigator
  never contains it (a test proves predictions are label-blind).
- Metrics are split at ``inject_time`` into pre/post windows. Each
  ``<service>_<family>`` series becomes two telemetry signals:
  a robust z-score of the post-fault median against the pre-fault
  median/MAD (capped at +/-50), and the relative change of the median.
- The investigator walk mirrors the simulator one — hypotheses per
  service, tested against telemetry, dead ends recorded — with
  continuous scoring, because real telemetry does not pass/fail
  cleanly: a service scores its strongest resource anomaly
  (cpu/mem/diskio/socket) plus its *isolated* latency anomaly
  (own latency-90 z minus the worst dependency's), so latency that
  merely propagated from a dependency does not indict the caller.
- Fault type is derived at the predicted service from which resource
  family moved (relative-change rules; see ``classify_fault``).

Honesty notes: only 5 of Online Boutique's 11 services ever appear as
true roots, which makes top-1 easier than the raw number looks; the
z-score thresholds were chosen from signal semantics, not tuned per
case; fault-type accuracy is reported separately and is much weaker
than service localization, because stressors move several resources
at once. See docs/data-sources.md.
"""

from __future__ import annotations

import json
import math
import statistics
from dataclasses import dataclass, field
from pathlib import Path

from .models import Environment, Incident

# Online Boutique topology: service -> services it calls.
OB_TOPOLOGY: dict[str, tuple[str, ...]] = {
    "frontend": (
        "checkoutservice", "productcatalogservice", "currencyservice",
        "cartservice", "recommendationservice", "shippingservice", "adservice",
    ),
    "checkoutservice": (
        "productcatalogservice", "shippingservice", "paymentservice",
        "emailservice", "currencyservice", "cartservice",
    ),
    "recommendationservice": ("productcatalogservice",),
    "cartservice": ("redis",),
    "adservice": (),
    "currencyservice": (),
    "emailservice": (),
    "paymentservice": (),
    "productcatalogservice": (),
    "redis": (),
    "shippingservice": (),
}

RESOURCE_FAMILIES = ("cpu", "mem", "diskio", "socket")
Z_CAP = 50.0


@dataclass(frozen=True)
class CaseLabel:
    """Ground truth. Scorer-only; never passed to the investigator."""

    service: str
    fault: str


@dataclass
class RcaCase:
    name: str
    incident: Incident  # telemetry + symptoms only; no label inside
    label: CaseLabel


@dataclass
class Prediction:
    case: str
    service: str
    fault: str
    scores: dict[str, float] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)


def parse_label(case_name: str) -> CaseLabel:
    parts = case_name.split("_")
    if len(parts) < 4 or not parts[0].startswith("re"):
        raise ValueError(f"not an RCAEval case directory name: {case_name!r}")
    return CaseLabel(service=parts[1], fault=parts[2])


def _median(values: list[float]) -> float:
    return statistics.median(values)


def series_signals(
    columns: dict[str, list[float | None]], inject_time: float
) -> dict[str, float]:
    """Per-series anomaly signals: robust z + relative change, post vs pre."""
    times = columns.get("time") or []
    pre_idx = [i for i, t in enumerate(times) if t is not None and t < inject_time]
    post_idx = [i for i, t in enumerate(times) if t is not None and t >= inject_time]
    if not pre_idx or not post_idx:
        raise ValueError("metrics do not straddle inject_time")
    signals: dict[str, float] = {}
    for name, values in columns.items():
        if name == "time":
            continue
        pre = [values[i] for i in pre_idx if values[i] is not None]
        post = [values[i] for i in post_idx if values[i] is not None]
        if not pre or not post:
            continue
        pre_med = _median(pre)
        post_med = _median(post)
        mad = _median([abs(v - pre_med) for v in pre])
        # Scale floor: 5% of the pre median, so near-constant series
        # (diskio pinned at 0) cannot produce astronomical z-scores.
        scale = max(1.4826 * mad, abs(pre_med) * 0.05, 1e-9)
        z = (post_med - pre_med) / scale
        signals[f"{name}_z"] = max(-Z_CAP, min(Z_CAP, z))
        signals[f"{name}_rel"] = (post_med - pre_med) / (abs(pre_med) + 1e-9)
    return signals


def _load_columns(case_dir: Path) -> dict[str, list[float | None]]:
    """Metrics columns from metrics.json (stdlib) or metrics.parquet."""
    json_path = case_dir / "metrics.json"
    if json_path.exists():
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        # Zenodo original layout: {column: [values]} or list of row dicts.
        if isinstance(raw, dict):
            return {k: list(v) for k, v in raw.items()}
        columns: dict[str, list[float | None]] = {}
        for row in raw:
            for key, value in row.items():
                columns.setdefault(key, []).append(value)
        return columns
    parquet_path = case_dir / "metrics.parquet"
    if parquet_path.exists():
        try:
            import pyarrow.parquet as pq
        except ImportError as exc:
            raise RuntimeError(
                "reading metrics.parquet needs pyarrow "
                "(pip install pyarrow), or use the Zenodo metrics.json layout"
            ) from exc
        return pq.read_table(parquet_path).to_pydict()
    raise FileNotFoundError(f"no metrics.json/metrics.parquet in {case_dir}")


def load_case(case_dir: Path) -> RcaCase:
    """One case directory -> incident (label-free) + scorer label."""
    label = parse_label(case_dir.name)
    inject_time = float((case_dir / "inject_time.txt").read_text().strip())
    telemetry = series_signals(_load_columns(case_dir), inject_time)
    # Symptoms are what an alert would say: the loudest latency/workload
    # movers, named without any label information.
    latency = sorted(
        ((v, k) for k, v in telemetry.items() if k.endswith("_latency-90_z")),
        reverse=True,
    )
    symptoms = tuple(
        f"{name.removesuffix('_latency-90_z')} latency-90 anomalous (z={value:.0f})"
        for value, name in latency[:3]
        if value >= 5
    ) or ("latency anomalous",)
    incident = Incident(
        id=case_dir.name,
        service="frontend",
        symptoms=symptoms,
        environment=Environment(service_versions={}, config={}),
        telemetry=telemetry,
        # root_cause / verified_fix intentionally left blank: the
        # investigator must earn the answer from telemetry alone.
    )
    return RcaCase(name=case_dir.name, incident=incident, label=label)


def load_cases(data_dir: Path, limit: int | None = None) -> list[RcaCase]:
    dirs = sorted(
        p for p in Path(data_dir).iterdir()
        if p.is_dir() and (p / "inject_time.txt").exists()
    )
    if limit is not None:
        dirs = dirs[:limit]
    return [load_case(d) for d in dirs]


def service_scores(telemetry: dict[str, float]) -> dict[str, float]:
    """Hypothesis score per service: resource anomaly + isolated latency."""
    scores: dict[str, float] = {}
    for service, deps in OB_TOPOLOGY.items():
        resource = max(
            (telemetry.get(f"{service}_{fam}_z", -Z_CAP) for fam in RESOURCE_FAMILIES),
            default=-Z_CAP,
        )
        latency = telemetry.get(f"{service}_latency-90_z", 0.0)
        dep_latency = max(
            [telemetry.get(f"{d}_latency-90_z", 0.0) for d in deps] + [0.0]
        )
        isolated = max(0.0, latency - dep_latency)
        scores[service] = resource + isolated
    return scores


def classify_fault(telemetry: dict[str, float], service: str) -> str:
    """Fault type from which resource family moved at the service.

    Relative-change rules, ordered by specificity. Disk stress also
    burns CPU and memory, and memory stress burns CPU, so the most
    distinctive mover wins; delay/loss move no resource, and packet
    loss additionally collapses completed workload.
    """
    rel = lambda fam: telemetry.get(f"{service}_{fam}_rel", 0.0)  # noqa: E731
    if rel("diskio") > 10:
        return "disk"
    if rel("socket") >= 1.5 and rel("cpu") < 1:
        return "socket"
    if rel("mem") > 2 and rel("mem") > rel("cpu"):
        return "mem"
    if rel("cpu") > 2:
        return "cpu"
    if rel("workload") <= -0.25:
        return "loss"
    return "delay"


def investigate(incident: Incident) -> Prediction:
    """Fault-graph walk over Online Boutique; label-blind by construction."""
    telemetry = incident.telemetry
    scores = service_scores(telemetry)
    ranked = sorted(scores.items(), key=lambda p: (-p[1], p[0]))
    service, top = ranked[0]
    fault = classify_fault(telemetry, service)
    evidence = [
        f"hypothesis {svc}: score {score:.1f} "
        f"(resource z={max((telemetry.get(f'{svc}_{f}_z', 0.0) for f in RESOURCE_FAMILIES), default=0.0):.1f}, "
        f"latency-90 z={telemetry.get(f'{svc}_latency-90_z', 0.0):.1f})"
        + (" — surviving hypothesis" if svc == service else " — dead end")
        for svc, score in ranked[:4]
    ]
    if not math.isfinite(top):
        raise RuntimeError(f"no finite hypothesis score for {incident.id}")
    return Prediction(
        case=incident.id, service=service, fault=fault,
        scores=scores, evidence=evidence,
    )


@dataclass
class RcaReport:
    cases: int
    service_top1: int
    fault_top1: int  # fault correct at the predicted service
    joint_top1: int  # service and fault both correct
    by_fault: dict[str, tuple[int, int]]  # fault -> (service hits, cases)

    def format(self) -> str:
        lines = [
            f"RCAEval RE2-OB: {self.cases} cases "
            "(Online Boutique, metrics only)",
            f"root-cause service top-1: {self.service_top1}/{self.cases} "
            f"({100 * self.service_top1 / max(self.cases, 1):.1f}%)",
            f"fault type top-1:         {self.fault_top1}/{self.cases} "
            f"({100 * self.fault_top1 / max(self.cases, 1):.1f}%)",
            f"joint service+fault:      {self.joint_top1}/{self.cases} "
            f"({100 * self.joint_top1 / max(self.cases, 1):.1f}%)",
            "",
            "service localization by fault type:",
        ]
        for fault in sorted(self.by_fault):
            hits, total = self.by_fault[fault]
            lines.append(f"  {fault:<8} {hits}/{total}")
        lines += [
            "",
            "Caveats: only 5 of 11 services are ever true roots; "
            "fault-type is weak because stressors move several resources. "
            "See docs/data-sources.md.",
        ]
        return "\n".join(lines)


def evaluate(cases: list[RcaCase]) -> RcaReport:
    service_hits = fault_hits = joint_hits = 0
    by_fault: dict[str, tuple[int, int]] = {}
    for case in cases:
        pred = investigate(case.incident)
        service_ok = pred.service == case.label.service
        fault_ok = pred.fault == case.label.fault
        service_hits += service_ok
        fault_hits += fault_ok
        joint_hits += service_ok and fault_ok
        hits, total = by_fault.get(case.label.fault, (0, 0))
        by_fault[case.label.fault] = (hits + service_ok, total + 1)
    return RcaReport(
        cases=len(cases),
        service_top1=service_hits,
        fault_top1=fault_hits,
        joint_top1=joint_hits,
        by_fault=by_fault,
    )
