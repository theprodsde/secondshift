#!/usr/bin/env python3
"""Download RCAEval metrics subsets (not committed to git).

RCAEval (MIT) is a root-cause-analysis benchmark over microservice
telemetry: https://github.com/phamquiluan/RCAEval — paper arXiv:2412.17015.
The official Hugging Face dataset (phamquiluan/RCAEval) stores each
case as parquet; we fetch only `metrics.parquet` + `inject_time.txt`
per case and skip the much larger logs/traces.

Suites (metrics-only sizes): re2ob 90 cases ~14 MB (Online Boutique,
the tuning suite), re1ob 125 cases ~32 MB (Online Boutique, metric
only, 5 faults), re2ss 90 cases ~15 MB (Sock Shop), re1ss 125 cases
~15 MB (Sock Shop). RE1/RE2-SS are held-out validation: rules are
developed on RE2-OB and reported untouched on the others.

Usage:
    python3 scripts/download_rcaeval.py [--suite re2ob] [--out data/rcaeval]
    python3 scripts/download_rcaeval.py --suite re1ob --suite re2ss

Then:
    PYTHONPATH=src python3 -m secondshift rcaeval --data data/rcaeval

Reading parquet needs pyarrow (`pip install pyarrow`); the adapter also
accepts the original Zenodo layout (`metrics.json` per case), which is
pure stdlib. See docs/data-sources.md for provenance and caveats.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HF = "https://huggingface.co"
DATASET = "phamquiluan/RCAEval"
FILES = ("metrics.parquet", "inject_time.txt")
SUITES = ("re1ob", "re1ss", "re1tt", "re2ob", "re2ss", "re2tt")
# Per-request timeout: a stalled CDN connection must fail, not hang a
# 430-case download forever.
TIMEOUT_S = 60


def case_names(suites: tuple[str, ...]) -> list[str]:
    """Case directory names for the suites, from the dataset tree API.

    The tree API paginates via Link headers; follow them all or the
    later suites silently vanish.
    """
    url: str | None = f"{HF}/api/datasets/{DATASET}/tree/main?recursive=true"
    names: list[str] = []
    while url:
        with urllib.request.urlopen(url, timeout=TIMEOUT_S) as resp:
            tree = json.load(resp)
            link = resp.headers.get("Link", "")
        names += [
            entry["path"]
            for entry in tree
            if entry["type"] == "directory"
            and entry["path"].split("_")[0] in suites
        ]
        url = None
        for part in link.split(","):
            if 'rel="next"' in part:
                url = part.split(";")[0].strip("<> ")
    return sorted(names)


def _download(url: str, target: Path, timeout: float = TIMEOUT_S) -> None:
    """Stream to a temp file, rename on success.

    Writing straight to the target would leave a partial file that the
    exists-check in fetch() then treats as a completed download.
    """
    tmp = target.with_suffix(target.suffix + ".part")
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp, \
                open(tmp, "wb") as fh:
            shutil.copyfileobj(resp, fh)
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def fetch(case: str, out: Path) -> str:
    dest = out / case
    dest.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        target = dest / name
        if target.exists() and target.stat().st_size > 0:
            continue
        url = f"{HF}/datasets/{DATASET}/resolve/main/{case}/{name}"
        _download(url, target)
    return case


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="data/rcaeval")
    parser.add_argument(
        "--suite", action="append", choices=SUITES, default=None,
        help="suite to download (repeatable; default re2ob)",
    )
    parser.add_argument("--limit", type=int, default=None,
                        help="max cases (must be >= 0)")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 0:
        parser.error("--limit must be >= 0")
    suites = tuple(args.suite or ["re2ob"])
    cases = case_names(suites)
    if args.limit:
        cases = cases[: args.limit]
    out = Path(args.out)
    done: list[str] = []
    failures: list[str] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {pool.submit(fetch, case, out): case for case in cases}
        for future, case in futures.items():
            try:
                done.append(future.result())
            except (urllib.error.URLError, OSError) as exc:
                failures.append(f"{case}: {exc}")
    if failures:
        # Partial success is reported, not hidden: downloaded cases are
        # usable, failed ones are named for a re-run (fetch is resumable).
        print(f"warning: {len(failures)} case(s) failed:", file=sys.stderr)
        for failure in failures[:10]:
            print(f"  {failure}", file=sys.stderr)
    total = sum(
        f.stat().st_size
        for case in done
        for f in (out / case).rglob("*")
        if f.is_file()
    )
    print(
        f"downloaded {len(done)} cases ({', '.join(suites)}) "
        f"to {out} ({total / 1e6:.1f} MB)"
    )
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
