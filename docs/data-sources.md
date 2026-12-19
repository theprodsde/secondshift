# Data sources: RCAEval validation + postmortem seed pack

SecondShift's simulator is deterministic and scripted, which is right
for a demo and insufficient as evidence. Two external data sources
close that gap: a labeled telemetry benchmark for the Investigator,
and real incident history for shared memory.

## RCAEval (investigator validation)

- **What:** RCAEval, a root-cause-analysis benchmark over microservice
  telemetry (WWW 2025, arXiv:2412.17015), MIT licensed.
  Code: https://github.com/phamquiluan/RCAEval ·
  Data mirror: https://huggingface.co/datasets/ShivriX/RCAEval ·
  Originals: Zenodo record 14590730.
- **Subset used:** RE2-OB — Online Boutique, 90 cases
  (5 root-cause services × 6 fault types × 3 repetitions), metrics
  only. Logs/traces are skipped; metrics are the smallest sufficient
  signal and keep the download at ~14 MB.
- **Not committed:** raw data lives in `data/rcaeval/` (gitignored).
  Fetch it with `python3 scripts/download_rcaeval.py`, then
  `PYTHONPATH=src python3 -m secondshift rcaeval --data data/rcaeval`.
  Parquet cases need `pip install pyarrow`; the Zenodo `metrics.json`
  layout works with the standard library alone. Small synthetic
  fixtures in the exact case layout live in `tests/fixtures/rcaeval/`
  so CI tests the adapter without the download.
- **Method:** metrics split at `inject_time`; each series becomes a
  robust z-score (post-fault median vs pre-fault median/MAD, capped)
  plus relative change. A service scores its strongest resource
  anomaly (cpu/mem/diskio/socket) plus its isolated latency anomaly
  (own latency-90 z minus worst dependency's), so propagated latency
  does not indict callers. Fault type is classified at the predicted
  service from which resource family moved. The case-name label is
  parsed by the scorer only; the investigator never sees it
  (label-blindness is unit-tested).

### Measured result (19 Dec 2026, all 90 RE2-OB cases)

```
root-cause service top-1: 87/90 (96.7%)
fault type top-1:         60/90 (66.7%)
joint service+fault:      57/90 (63.3%)
service localization by fault: cpu 15/15, delay 12/15, disk 15/15,
                               loss 15/15, mem 15/15, socket 15/15
```

### Caveats (read before quoting)

- Only 5 of Online Boutique's 11 services ever appear as true roots
  (checkout, currency, email, productcatalog, recommendation), which
  makes top-1 easier than the headline number suggests.
- Fault-type accuracy is much weaker than localization because the
  stressors move several resources at once (disk stress also burns
  CPU and memory). We report it separately rather than hiding it.
- Thresholds come from signal semantics, not per-case tuning; the
  three delay misses are cases where isolated latency pointed at a
  caller instead of the root.
- Metrics-only: logs/traces would likely help fault typing; that is
  future work, not a silent omission.

## Postmortem seed pack (shared-memory history)

- **What:** `data/seedpack/postmortems.json` — 28 curated real public
  postmortems (config, database, network, cache, retry/queue,
  deploy, certificate/time, capacity), each with title, org, year,
  category, symptoms, root cause, fix, source URL, and attribution.
- **Provenance:** source list is the community index
  https://github.com/danluu/post-mortems; every entry links the
  original postmortem. Summaries are written for SecondShift in our
  own words from the public facts — no copied text. Wikimedia's
  incident documentation (CC BY-SA) is the openly licensed corpus we
  will draw on if the pack grows; current entries attribute their
  publishing orgs individually in `license_note`.
- **Use:** `PYTHONPATH=src python3 -m secondshift seed` (in-memory)
  or `seed --store meko` (datapack). Seeding goes through the normal
  store interface, one MemoryRecord per postmortem.
- **Gate semantics:** seeded records carry no environment fingerprint
  and no timestamp — they are foreign, historical incidents. The
  verification gate therefore caps reuse at `verify`: seeded memory
  informs triage and investigation but is never blindly replayed.
  A test proves seed → recall → gate-verify end to end.
