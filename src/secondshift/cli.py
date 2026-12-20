"""Command line entry point: `python -m secondshift demo`.

The CLI is the composition root and the error boundary: library code
raises specific errors (MekoError, ValueError); main() turns expected
user/configuration errors into a one-line stderr message and exit code
2, never a traceback. Unexpected bugs still traceback — hiding them
would violate the same rule. Logging is configured here only; library
modules just getLogger(__name__).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

from .agents import handle_incident_traced
from .meko import MekoError
from .memory import InMemoryStore
from .simulator import scenario_a, scenario_b, scenario_c


def _store(name: str):
    if name == "meko":
        from .memory import MekoStore

        return MekoStore()  # raises loudly if MEKO_ENDPOINT is unset
    return InMemoryStore()


def demo(store_name: str = "memory", trace_out: str | None = None) -> None:
    store = _store(store_name)
    print("SecondShift demo — cold, warm, refused\n")
    results = []
    traces = []
    for label, incident in (
        ("Act 1 (cold)", scenario_a()),
        ("Act 2 (warm)", scenario_b()),
        ("Act 3 (drifted)", scenario_c()),
    ):
        print(f"{label}: {incident.id} on {incident.service}")
        metrics, log, trace = handle_incident_traced(incident, store)
        traces.append(trace)
        for line in log:
            print(f"  {line}")
        print(
            f"  -> path={metrics.path} steps={metrics.steps} "
            f"tokens~{metrics.tokens_estimate} {metrics.elapsed_ms:.1f}ms\n"
        )
        results.append(metrics)

    cold, warm = results[0], results[1]
    if cold.tokens_estimate:
        saving = 100 * (1 - warm.tokens_estimate / cold.tokens_estimate)
        print(f"Warm run used ~{saving:.0f}% fewer tokens than the cold run.")
    if trace_out:
        from .trace import traces_to_json

        with open(trace_out, "w", encoding="utf-8") as fh:
            fh.write(traces_to_json(traces) + "\n")
        print(f"Audit trace written to {trace_out}")


def spike(write: bool, recall: bool) -> None:
    """Meko write/recall spike: two agent identities, one datapack.

    Run --write and --recall as separate processes to prove recall crosses
    sessions, not just objects. Needs MEKO_ENDPOINT (and MEKO_API_KEY for
    Meko Cloud) in the environment; see docs/meko-spike.md.
    """
    from .memory import MekoStore
    from .models import MemoryRecord

    store = MekoStore()
    probe = store.with_agent("secondshift-investigator")
    datapacks = store.client.list_datapacks(probe.conversation_id())
    names = [
        d.get("datapack_name") if isinstance(d, dict) else str(d)
        for d in datapacks
    ] if isinstance(datapacks, list) else datapacks
    print("Datapacks:", names)

    incident = scenario_a()
    if write:
        record = MemoryRecord(
            incident_id=incident.id,
            service=incident.service,
            symptoms=incident.symptoms,
            root_cause=incident.root_cause,
            verified_fix=incident.verified_fix,
            dead_ends=["restart db-proxy (symptoms returned in 5 min)"],
            environment=incident.environment,
            trace=["spike write by investigator agent"],
        )
        store.with_agent("secondshift-investigator").save(record)
        print(f"[investigator] wrote memory for {incident.id}")

    if recall:
        hits = store.with_agent("secondshift-triage").search(scenario_b())
        if not hits:
            raise SystemExit("SPIKE FAILED: triage recalled nothing")
        hit = hits[0]
        print(f"[triage] recalled {hit.incident_id}: {hit.root_cause}")
        print(f"[triage] verified fix: {hit.verified_fix}")
        fingerprint = hit.environment.fingerprint if hit.environment else "<none>"
        print(f"[triage] environment fingerprint: {fingerprint}")
        print("SPIKE OK: write by one agent, recall by another, same datapack")


def bench(store_name: str = "memory", markdown: bool = False) -> None:
    from .bench import format_benchmark, format_benchmark_markdown, run_benchmark
    from .memory import MekoStore

    if store_name == "meko":
        # One shared datapack across scenarios, like production.
        shared = MekoStore()
        rows = run_benchmark(store_factory=lambda: shared)
    else:
        rows = run_benchmark()
    print(format_benchmark_markdown(rows) if markdown else format_benchmark(rows))


def dashboard(store_name: str = "memory", out: str | None = None,
              port: int = 8765) -> None:
    """Render the ops console from real demo traces + benchmark.

    --out writes one self-contained HTML file; otherwise serves it on
    localhost with the stdlib HTTP server. No build step either way.
    """
    from .bench import run_benchmark
    from .dashboard import demo_traces, render_dashboard

    page = render_dashboard(demo_traces(_store(store_name)), run_benchmark())
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(page)
        print(f"Dashboard written to {out}")
        return
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = page.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            # Self-contained page: no external resources, no scripts.
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'",
            )
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keep the console clean
            pass

    try:
        server = HTTPServer(("127.0.0.1", port), Handler)
    except OSError as exc:
        raise SystemExit(
            f"cannot serve dashboard on 127.0.0.1:{port}: {exc}. "
            "Try --port with a free port, or --out dashboard.html"
        ) from exc
    print(f"SecondShift dashboard at http://127.0.0.1:{port}/ (Ctrl-C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\ndashboard stopped")
    finally:
        server.server_close()


def rcaeval(data: str, limit: int | None = None) -> None:
    """Validate the investigator on RCAEval real telemetry, per suite.

    Data is not committed; fetch it with scripts/download_rcaeval.py.
    Parquet cases need pyarrow; metrics.json cases are stdlib-only.
    """
    from pathlib import Path

    from .rcaeval import evaluate_by_suite, load_cases

    data_dir = Path(data)
    if not data_dir.is_dir():
        raise SystemExit(
            f"no RCAEval data at {data_dir}; run "
            "scripts/download_rcaeval.py first (see docs/data-sources.md)"
        )
    cases = load_cases(data_dir, limit=limit)
    if not cases:
        raise SystemExit(
            f"no RCAEval cases under {data_dir}; run "
            "scripts/download_rcaeval.py first (see docs/data-sources.md)"
        )
    reports = evaluate_by_suite(cases)
    print("\n\n".join(r.format() for r in reports.values()))


def seed(store_name: str = "memory", path: str | None = None) -> None:
    """Seed shared memory with the real-postmortem pack."""
    from pathlib import Path

    from .seedpack import seed_store

    store = _store(store_name)
    count = seed_store(store, Path(path) if path else None)
    print(
        f"Seeded {count} postmortem memories into "
        f"{'Meko datapack' if store_name == 'meko' else 'in-memory store'} "
        "(gate caps foreign historical fixes at verify)"
    )


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError(f"must be >= 0, got {number}")
    return number


def _port(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError(f"port must be 1-65535, got {number}")
    return number


def _configure_logging(verbose: bool) -> None:
    """CLI owns logging config; default shows warnings only (demo-clean).

    -v/--verbose or SECONDSHIFT_LOG_LEVEL=DEBUG turns on library logs.
    """
    level_name = os.environ.get("SECONDSHIFT_LOG_LEVEL", "").upper()
    level = logging.DEBUG if verbose else getattr(logging, level_name, logging.WARNING)
    logging.basicConfig(level=level, format="%(levelname)s %(name)s: %(message)s")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="secondshift")
    parser.add_argument("-v", "--verbose", action="store_true",
                        help="show library logs (or set SECONDSHIFT_LOG_LEVEL)")
    sub = parser.add_subparsers(dest="command", required=True)
    demo_parser = sub.add_parser("demo")
    demo_parser.add_argument("--store", choices=("memory", "meko"), default="memory")
    demo_parser.add_argument("--trace-out", metavar="FILE",
                             help="write the audit trace JSON to FILE")
    bench_parser = sub.add_parser("bench")
    bench_parser.add_argument("--store", choices=("memory", "meko"), default="memory")
    bench_parser.add_argument("--markdown", action="store_true",
                              help="submission-ready markdown table")
    dash_parser = sub.add_parser("dashboard")
    dash_parser.add_argument("--store", choices=("memory", "meko"), default="memory")
    dash_parser.add_argument("--out", metavar="FILE",
                             help="write static HTML instead of serving")
    dash_parser.add_argument("--port", type=_port, default=8765)
    spike_parser = sub.add_parser("spike")
    spike_parser.add_argument("--write", action="store_true")
    spike_parser.add_argument("--recall", action="store_true")
    rca_parser = sub.add_parser("rcaeval")
    rca_parser.add_argument("--data", default="data/rcaeval",
                            help="case directory (scripts/download_rcaeval.py)")
    rca_parser.add_argument("--limit", type=_positive_int, default=None)
    seed_parser = sub.add_parser("seed")
    seed_parser.add_argument("--store", choices=("memory", "meko"), default="memory")
    seed_parser.add_argument("--path", default=None,
                             help="seedpack JSON (default data/seedpack/postmortems.json)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    _configure_logging(args.verbose)
    try:
        if args.command == "demo":
            demo(store_name=args.store, trace_out=args.trace_out)
        elif args.command == "bench":
            bench(store_name=args.store, markdown=args.markdown)
        elif args.command == "dashboard":
            dashboard(store_name=args.store, out=args.out, port=args.port)
        elif args.command == "spike":
            spike(write=args.write or not args.recall, recall=args.recall or not args.write)
        elif args.command == "rcaeval":
            rcaeval(data=args.data, limit=args.limit)
        elif args.command == "seed":
            seed(store_name=args.store, path=args.path)
    except (MekoError, ValueError, RuntimeError, OSError) as exc:
        # Expected user/configuration failure: actionable line, no traceback.
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
