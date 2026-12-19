"""Command line entry point: `python -m secondshift demo`."""

from __future__ import annotations

import argparse

from .agents import handle_incident
from .memory import InMemoryStore
from .simulator import scenario_a, scenario_b, scenario_c


def demo() -> None:
    store = InMemoryStore()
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
            f"tokens~{metrics.tokens_estimate}\n"
        )
        results.append(metrics)

    cold, warm = results[0], results[1]
    if cold.tokens_estimate:
        saving = 100 * (1 - warm.tokens_estimate / cold.tokens_estimate)
        print(f"Warm run used ~{saving:.0f}% fewer tokens than the cold run.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="secondshift")
    parser.add_subparsers(dest="command", required=True).add_parser("demo")
    args = parser.parse_args()
    if args.command == "demo":
        demo()


if __name__ == "__main__":
    main()
