#!/usr/bin/env python3
"""Download the RCAEval RE2-OB metrics subset (not committed to git).

RCAEval (MIT) is a root-cause-analysis benchmark over microservice
telemetry: https://github.com/phamquiluan/RCAEval — paper arXiv:2412.17015.
The Hugging Face mirror (ShivriX/RCAEval) stores each case as parquet;
we fetch only `metrics.parquet` + `inject_time.txt` per case (~14 MB
total for the 90 RE2-OB cases) and skip the much larger logs/traces.

Usage:
    python3 scripts/download_rcaeval.py [--out data/rcaeval] [--limit N]

Then:
    PYTHONPATH=src python3 -m secondshift rcaeval --data data/rcaeval

Reading parquet needs pyarrow (`pip install pyarrow`); the adapter also
accepts the original Zenodo layout (`metrics.json` per case), which is
pure stdlib. See docs/data-sources.md for provenance and caveats.
"""

from __future__ import annotations

import argparse
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HF = "https://huggingface.co"
DATASET = "ShivriX/RCAEval"
FILES = ("metrics.parquet", "inject_time.txt")


def case_names() -> list[str]:
    """RE2-OB case directory names, from the dataset tree API."""
    url = f"{HF}/api/datasets/{DATASET}/tree/main?recursive=true"
    with urllib.request.urlopen(url) as resp:  # noqa: S310 - fixed HF URL
        tree = json.load(resp)
    return sorted(
        entry["path"]
        for entry in tree
        if entry["type"] == "directory" and entry["path"].startswith("re2ob_")
    )


def fetch(case: str, out: Path) -> str:
    dest = out / case
    dest.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        target = dest / name
        if target.exists() and target.stat().st_size > 0:
            continue
        url = f"{HF}/datasets/{DATASET}/resolve/main/{case}/{name}"
        urllib.request.urlretrieve(url, target)  # noqa: S310 - fixed HF URL
    return case


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="data/rcaeval")
    parser.add_argument("--limit", type=int, default=None)
    args = parser.parse_args()
    cases = case_names()
    if args.limit:
        cases = cases[: args.limit]
    out = Path(args.out)
    with ThreadPoolExecutor(max_workers=8) as pool:
        done = list(pool.map(lambda c: fetch(c, out), cases))
    total = sum(f.stat().st_size for f in out.rglob("*") if f.is_file())
    print(f"downloaded {len(done)} cases to {out} ({total / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
