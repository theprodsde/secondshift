"""Command line entry point: `python -m secondshift demo`."""

from __future__ import annotations

import argparse

from .agents import handle_incident
from .memory import InMemoryStore
from .simulator import scenario_a, scenario_b, scenario_c


def _store(name: str):
    if name == "meko":
        from .memory import MekoStore

        return MekoStore()  # raises loudly if MEKO_ENDPOINT is unset
    return InMemoryStore()


def demo(store_name: str = "memory") -> None:
    store = _store(store_name)
    print("SecondShift demo — cold, warm, refused\n")
    results = []
    for label, incident in (
        ("Act 1 (cold)", scenario_a()),
        ("Act 2 (warm)", scenario_b()),
        ("Act 3 (drifted)", scenario_c()),
    ):
        print(f"{label}: {incident.id} on {incident.service}")
        metrics, log = handle_incident(incident, store)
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
    print("Datapacks:", [d.get("datapack_name") for d in datapacks])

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
        print(f"[triage] environment fingerprint: {hit.environment.fingerprint}")
        print("SPIKE OK: write by one agent, recall by another, same datapack")


def bench(store_name: str = "memory") -> None:
    from .bench import format_benchmark, run_benchmark
    from .memory import MekoStore

    if store_name == "meko":
        # One shared datapack across scenarios, like production.
        shared = MekoStore()
        rows = run_benchmark(store_factory=lambda: shared)
    else:
        rows = run_benchmark()
    print(format_benchmark(rows))


def main() -> None:
    parser = argparse.ArgumentParser(prog="secondshift")
    sub = parser.add_subparsers(dest="command", required=True)
    demo_parser = sub.add_parser("demo")
    demo_parser.add_argument("--store", choices=("memory", "meko"), default="memory")
    bench_parser = sub.add_parser("bench")
    bench_parser.add_argument("--store", choices=("memory", "meko"), default="memory")
    spike_parser = sub.add_parser("spike")
    spike_parser.add_argument("--write", action="store_true")
    spike_parser.add_argument("--recall", action="store_true")
    args = parser.parse_args()
    if args.command == "demo":
        demo(store_name=args.store)
    elif args.command == "bench":
        bench(store_name=args.store)
    elif args.command == "spike":
        spike(write=args.write or not args.recall, recall=args.recall or not args.write)


if __name__ == "__main__":
    main()
