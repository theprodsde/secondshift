"""RCAEval adapter: validate the Investigator on real labeled telemetry.

RCAEval (MIT, arXiv:2412.17015) injects faults into microservice
systems and records metrics/logs/traces with a known root-cause service
and fault type. Rules are developed on RE2-OB (Online Boutique, 90
cases, 5 root services x 6 faults x 3 reps) and validated untouched on
RE1-OB (125 cases, metric-only family set), RE2-SS and RE1-SS (Sock
Shop, 90 + 125 cases). Metrics only; logs/traces skipped. Download with
``scripts/download_rcaeval.py --suite <suite>``; data is gitignored.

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
  (cpu/mem/diskio/socket z) plus its *isolated* latency shift: the
  log relative change of median (latency-50) and tail (latency-90)
  latency beyond the worst dependency's. Median latency is the key
  discriminator for delay faults — the root's typical request slows,
  while a dependency of a slowed caller only shows tail latency on
  the occasional call (error analysis in docs/data-sources.md).
- Fault type is derived at the predicted service from resource
  signatures (see ``classify_fault``): each stressor has a family
  that *must* move (memory doubling for mem, socket count for
  socket, completed-workload collapse for loss), checked before
  families that merely *also* move (CPU burns under almost every
  stressor, so it is checked late and with a low bar).
- Services and topology are derived per system (Online Boutique /
  Sock Shop maps; unknown systems get service list from metric names
  and no dependency discount). RE1's family set (latency/load, no
  socket/diskio) is normalized onto the RE2 names.

Honesty notes: only 5 of each system's services ever appear as true
roots, which makes top-1 easier than the raw number looks; fault
typing is fundamentally limited where the discriminating series is
absent (RE1 has no diskio/socket series at all). See
docs/data-sources.md for per-suite numbers and confusion analysis.
"""

from __future__ import annotations

import json
import logging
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

# Sock Shop topology: service -> services it calls.
SS_TOPOLOGY: dict[str, tuple[str, ...]] = {
    "front-end": ("carts", "catalogue", "orders", "user", "payment", "shipping"),
    "carts": ("carts-db",),
    "catalogue": ("catalogue-db",),
    "orders": ("orders-db", "carts", "payment", "shipping", "user"),
    "payment": (),
    "shipping": ("rabbitmq",),
    "queue-master": ("rabbitmq", "shipping"),
    "user": ("user-db",),
    "carts-db": (),
    "catalogue-db": (),
    "orders-db": (),
    "user-db": (),
    "session-db": (),
    "rabbitmq": (),
    "rabbitmq-exporter": (),
}

RESOURCE_FAMILIES = ("cpu", "mem", "diskio", "socket")
Z_CAP = 50.0

logger = logging.getLogger(__name__)

# Fault-signature thresholds (relative change of post/pre medians).
# Each value is the observed signature boundary from RE2-OB error
# analysis; see classify_fault and docs/data-sources.md for why.
DISKIO_EXPLOSION_REL = 10.0       # diskio from ~zero baseline
WORKLOAD_COLLAPSE_REL = -0.4      # completed requests collapse: loss
MEM_DOUBLING_REL = 1.0            # resident memory at least doubles: mem
SOCKET_SURGE_REL = 1.2            # open sockets >= ~2.2x: socket
CPU_RISE_REL = 0.4                # CPU up >=40%, checked late: cpu
WORKLOAD_FALL_REL = -0.25         # weaker loss form
SOCKET_CHURN_REL = 0.9            # retransmission churn, weak loss form
# Service scoring weights: resource z cap and isolated-latency weight.
RESOURCE_Z_CAP = 15.0
ISOLATED_LATENCY_WEIGHT = 4.0
MEDIAN_LATENCY_WEIGHT = 2.0
TAIL_LATENCY_WEIGHT = 0.5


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


def series_signals(
    columns: dict[str, list[float | None]], inject_time: float
) -> dict[str, float]:
    """Per-series anomaly signals: robust z + relative change, post vs pre."""
    times = columns.get("time") or []
    ragged = [name for name, values in columns.items() if len(values) != len(times)]
    if ragged:
        raise ValueError(
            f"metrics columns have mismatched lengths vs time: {ragged[:3]}"
        )
    pre_idx = [i for i, t in enumerate(times) if t is not None and t < inject_time]
    post_idx = [i for i, t in enumerate(times) if t is not None and t >= inject_time]
    if not pre_idx or not post_idx:
        raise ValueError("metrics do not straddle inject_time")
    signals: dict[str, float] = {}
    for name, values in columns.items():
        if name == "time":
            continue
        # Walrus keeps the None-narrowing visible to the type checker;
        # a plain `values[i] is not None` filter does not narrow the
        # element type of the resulting list.
        pre = [v for i in pre_idx if (v := values[i]) is not None]
        post = [v for i in post_idx if (v := values[i]) is not None]
        if not pre or not post:
            continue
        pre_med = statistics.median(pre)
        post_med = statistics.median(post)
        mad = statistics.median([abs(v - pre_med) for v in pre])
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
        try:
            raw = json.loads(json_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{json_path} is not valid JSON: {exc}") from exc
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


def _normalize_families(signals: dict[str, float]) -> dict[str, float]:
    """RE1 family names onto RE2 names: latency -> latency-90, load -> workload.

    RE1 records a single latency series (no 50/90 split) and calls
    completed requests "load". Aliasing keeps one scoring path; the
    missing median-latency signal is a real RE1 limitation, not
    papered over by duplicating the tail series.
    """
    out = dict(signals)
    for key, value in signals.items():
        if key.endswith(("_latency_z", "_latency_rel")):
            out.setdefault(key.replace("_latency_", "_latency-90_"), value)
        elif key.endswith(("_load_z", "_load_rel")):
            out.setdefault(key.replace("_load_", "_workload_"), value)
    return out


def _services(telemetry: dict[str, float]) -> list[str]:
    """Service names derived from metric series names."""
    services = set()
    for key in telemetry:
        for suffix in ("_z", "_rel"):
            if key.endswith(suffix):
                stem = key[: -len(suffix)]
                service, _, _family = stem.rpartition("_")
                if service:
                    services.add(service)
    return sorted(services)


def _topology(telemetry: dict[str, float]) -> dict[str, tuple[str, ...]]:
    services = _services(telemetry)
    if "checkoutservice" in services:
        known = OB_TOPOLOGY
    elif "front-end" in services or "carts" in services:
        known = SS_TOPOLOGY
    else:
        known = {}
    return {svc: known.get(svc, ()) for svc in services}


def load_case(case_dir: Path) -> RcaCase:
    """One case directory -> incident (label-free) + scorer label."""
    label = parse_label(case_dir.name)
    try:
        inject_time = float((case_dir / "inject_time.txt").read_text().strip())
    except (OSError, ValueError) as exc:
        raise ValueError(
            f"case {case_dir.name}: unreadable inject_time.txt ({exc})"
        ) from exc
    telemetry = _normalize_families(
        series_signals(_load_columns(case_dir), inject_time)
    )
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
        service="front-end" if any(k.startswith("front-end_") for k in telemetry) else "frontend",
        symptoms=symptoms,
        environment=Environment(service_versions={}, config={}),
        telemetry=telemetry,
        # root_cause / verified_fix intentionally left blank: the
        # investigator must earn the answer from telemetry alone.
    )
    return RcaCase(name=case_dir.name, incident=incident, label=label)


def load_cases(data_dir: Path, limit: int | None = None) -> list[RcaCase]:
    if limit is not None and limit < 0:
        raise ValueError(f"limit must be >= 0, got {limit}")
    if not Path(data_dir).is_dir():
        raise ValueError(
            f"no RCAEval data directory at {data_dir}; run "
            "scripts/download_rcaeval.py first (see docs/data-sources.md)"
        )
    dirs = sorted(
        p for p in Path(data_dir).iterdir()
        if p.is_dir() and (p / "inject_time.txt").exists()
    )
    if limit is not None:
        dirs = dirs[:limit]
    return [load_case(d) for d in dirs]


def _latency_shift(telemetry: dict[str, float], service: str) -> float:
    """Log relative latency change, median + tail.

    Log scale because latency ratios span 1x-600x; the median term is
    what separates a root (typical request slowed) from a dependency
    of a slowed caller (only tail calls slow).
    """
    # Median weighted 4x the tail: a delay root slows the typical
    # request; its dependencies only show tail latency. RE1 has no
    # median series, so its single latency series counts as tail.
    shift = 0.0
    for fam, weight in (("latency-50", MEDIAN_LATENCY_WEIGHT), ("latency-90", TAIL_LATENCY_WEIGHT)):
        rel = telemetry.get(f"{service}_{fam}_rel", 0.0)
        if rel > 0:
            shift += weight * math.log1p(rel)
    return shift


def service_scores(telemetry: dict[str, float]) -> dict[str, float]:
    """Hypothesis score per service: resource anomaly + isolated latency."""
    scores: dict[str, float] = {}
    for service, deps in _topology(telemetry).items():
        # Resource z capped at 15: beyond that, magnitude reflects
        # how constant the baseline was, not how guilty the service
        # is, and uncapped z lets a caller's propagated saturation
        # outvote the root's latency signature.
        resource = min(
            RESOURCE_Z_CAP,
            max(
                (telemetry.get(f"{service}_{fam}_z", -Z_CAP)
                 for fam in RESOURCE_FAMILIES),
                default=-Z_CAP,
            ),
        )
        dep_shift = max(
            [_latency_shift(telemetry, d) for d in deps] + [0.0]
        )
        isolated = max(0.0, _latency_shift(telemetry, service) - dep_shift)
        # Latency shift is log-scale (max ~13); weight it so a pure
        # delay root (no resource anomaly) outranks dependencies whose
        # tail latency merely propagated, without letting latency
        # override a saturated resource elsewhere.
        scores[service] = resource + ISOLATED_LATENCY_WEIGHT * isolated
    return scores


def classify_fault(telemetry: dict[str, float], service: str) -> str:
    """Fault type from resource signatures at the service.

    Ordered by signature specificity — families that *must* move for a
    fault before families that merely also move:

    - disk: diskio explodes from a ~zero baseline (when the series
      exists; RE1 has no diskio series, so disk there is honestly
      indistinguishable from mem/cpu stress — see docs).
    - loss: completed workload collapses (>=40%): packets dropped,
      requests never finish. Checked before mem/socket because loss
      also churns sockets and retries burn memory.
    - mem: resident memory at least doubles. CPU fault never does
      this (<=~1.5x); memory stress always does, even when it also
      burns more CPU than the memory it allocated.
    - socket: open-socket count at least ~2.2x with no memory
      doubling; socket exhaustion is the only fault whose defining
      resource is connection count.
    - cpu: CPU up >=40% with none of the above. Low bar because a
      service already near saturation cannot multiply its CPU use;
      checked late because every stressor burns some CPU.
    - loss (weak form): socket churn up >=90% plus falling completed
      workload and no resource saturation — retransmission churn on
      a low-traffic service whose workload cannot collapse far.
    - delay: latency moved, nothing else did.
    """
    def rel(family: str) -> float:
        return telemetry.get(f"{service}_{family}_rel", 0.0)

    if rel("diskio") > DISKIO_EXPLOSION_REL:
        return "disk"
    if rel("workload") <= WORKLOAD_COLLAPSE_REL:
        return "loss"
    if rel("mem") > MEM_DOUBLING_REL:
        return "mem"
    if rel("socket") >= SOCKET_SURGE_REL:
        return "socket"
    if rel("cpu") > CPU_RISE_REL:
        return "cpu"
    if rel("workload") <= WORKLOAD_FALL_REL:
        return "loss"
    if rel("socket") >= SOCKET_CHURN_REL and rel("workload") < 0:
        return "loss"
    return "delay"


def investigate(incident: Incident) -> Prediction:
    """Fault-graph walk over the case system; label-blind by construction."""
    telemetry = incident.telemetry
    if not telemetry:
        raise RuntimeError(
            f"no telemetry signals for {incident.id}; cannot investigate "
            "without evidence (check the case metrics straddle inject_time)"
        )
    scores = service_scores(telemetry)
    if not scores:
        raise RuntimeError(
            f"no telemetry services derived for {incident.id}; metric "
            "series names do not match the <service>_<family> layout"
        )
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
    logger.debug("rcaeval %s -> %s/%s", incident.id, service, fault)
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
    confusion: dict[tuple[str, str], int] = field(default_factory=dict)
    label: str = "RCAEval"

    def format(self) -> str:
        lines = [
            f"{self.label}: {self.cases} cases (metrics only)",
            (f"root-cause service top-1: {self.service_top1}/{self.cases} "
            f"({100 * self.service_top1 / max(self.cases, 1):.1f}%)"),
            (f"fault type top-1:         {self.fault_top1}/{self.cases} "
            f"({100 * self.fault_top1 / max(self.cases, 1):.1f}%)"),
            (f"joint service+fault:      {self.joint_top1}/{self.cases} "
            f"({100 * self.joint_top1 / max(self.cases, 1):.1f}%)"),
            "",
            "service localization by fault type:",
        ]
        for fault in sorted(self.by_fault):
            hits, total = self.by_fault[fault]
            lines.append(f"  {fault:<8} {hits}/{total}")
        misses = [
            (true, pred, n)
            for (true, pred), n in sorted(self.confusion.items())
            if true != pred
        ]
        if misses:
            lines += ["", "fault-type confusions (true -> predicted):"]
            lines += [f"  {true} -> {pred}: {n}" for true, pred, n in misses]
        lines += [
            "",
            ("Caveats: only 5 services per system are ever true roots; "
            "RE1 has no diskio/socket series. See docs/data-sources.md."),
        ]
        return "\n".join(lines)


def evaluate(cases: list[RcaCase], label: str = "RCAEval") -> RcaReport:
    service_hits = fault_hits = joint_hits = 0
    by_fault: dict[str, tuple[int, int]] = {}
    confusion: dict[tuple[str, str], int] = {}
    for case in cases:
        pred = investigate(case.incident)
        service_ok = pred.service == case.label.service
        fault_ok = pred.fault == case.label.fault
        service_hits += service_ok
        fault_hits += fault_ok
        joint_hits += service_ok and fault_ok
        hits, total = by_fault.get(case.label.fault, (0, 0))
        by_fault[case.label.fault] = (hits + service_ok, total + 1)
        key = (case.label.fault, pred.fault)
        confusion[key] = confusion.get(key, 0) + 1
    logger.info(
        "rcaeval %s: %d cases, service %d, fault %d",
        label, len(cases), service_hits, fault_hits,
    )
    return RcaReport(
        cases=len(cases),
        service_top1=service_hits,
        fault_top1=fault_hits,
        joint_top1=joint_hits,
        by_fault=by_fault,
        confusion=confusion,
        label=label,
    )


SUITE_NAMES = {
    "re1ob": "RE1-OB (Online Boutique)",
    "re1ss": "RE1-SS (Sock Shop)",
    "re1tt": "RE1-TT (Train Ticket)",
    "re2ob": "RE2-OB (Online Boutique)",
    "re2ss": "RE2-SS (Sock Shop)",
    "re2tt": "RE2-TT (Train Ticket)",
}


def evaluate_by_suite(cases: list[RcaCase]) -> dict[str, RcaReport]:
    """Per-suite reports, keyed by case-name prefix (re2ob, re1ss, ...)."""
    grouped: dict[str, list[RcaCase]] = {}
    for case in cases:
        grouped.setdefault(case.name.split("_")[0], []).append(case)
    return {
        suite: evaluate(group, label=SUITE_NAMES.get(suite, suite))
        for suite, group in sorted(grouped.items())
    }
