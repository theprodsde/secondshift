# Data sources: RCAEval validation + postmortem seed pack

SecondShift's simulator is deterministic and scripted, which is right
for a demo and insufficient as evidence. Two external data sources
close that gap: a labeled telemetry benchmark for the Investigator,
and real incident history for shared memory.

## RCAEval (investigator validation)

- **What:** RCAEval, a root-cause-analysis benchmark over microservice
  telemetry (WWW 2025, arXiv:2412.17015), MIT licensed.
  Code: https://github.com/phamquiluan/RCAEval ·
  Data: https://huggingface.co/datasets/phamquiluan/RCAEval
  (official; per-case parquet) · Originals: Zenodo record 14590730.
- **Suites used (metrics only, 430 cases):** RE2-OB (Online Boutique,
  90) is the development suite. RE1-OB (125), RE2-SS (Sock Shop, 90)
  and RE1-SS (125) are held-out validation — rules were developed from
  RE2-OB error analysis and reported untouched on the others. Logs/
  traces skipped. RE1 records a reduced family set (cpu/mem/latency/
  load/error — no diskio, socket, or median/tail latency split);
  families are normalized onto RE2 names (latency→latency-90,
  load→workload), missing signals are not fabricated.
- **Not committed:** raw data lives in `data/rcaeval/` (gitignored).
  Fetch with `python3 scripts/download_rcaeval.py --suite re2ob`
  (repeat `--suite` for re1ob/re2ss/re1ss), then
  `PYTHONPATH=src python3 -m secondshift rcaeval --data data/rcaeval`
  prints per-suite reports with fault-type confusions. Parquet needs
  `pip install pyarrow`; Zenodo `metrics.json` layout is stdlib-only.
  Synthetic fixtures in `tests/fixtures/rcaeval/` keep CI download-free.
- **Method:** metrics split at `inject_time`; each series becomes a
  robust z-score (post median vs pre median/MAD, capped) plus relative
  change. A service scores its strongest resource anomaly (z capped
  at 15 — beyond that magnitude reflects baseline constancy, not
  guilt) plus isolated latency shift: log relative change of median
  latency weighted 4x the tail, beyond the worst dependency's.
  Fault type is classified from resource signatures ordered by
  specificity (families that *must* move before families that merely
  also move). Labels are parsed by the scorer only; label-blindness
  is unit-tested.

### Error analysis that drove the rules (RE2-OB, first version)

First version: service 87/90, fault type 60/90. Confusions:
mem→cpu 7, disk→mem/cpu 5, socket→cpu/delay 9, loss→socket/delay 6,
cpu→delay 3; all 3 service misses were checkout delay.

- **Delay misses:** injected delay at checkout slowed its *median*
  latency ~20x, while dependencies showed only tail latency
  (latency-90 up 28–47x, median ~flat). Tail-z isolation indicted
  the dependencies. Fix: median-weighted log latency shift.
- **Mem→cpu:** memory stress burns more CPU (rel up to 63x) than the
  memory it allocates; but CPU fault never doubles memory (≤1.46x)
  and mem stress always does (≥3.3x). Fix: memory-doubling signature
  checked before CPU, regardless of CPU magnitude.
- **Socket→cpu/delay:** socket count always ≥2.44x; secondary CPU
  burn or a 1.44x socket rise under the old 1.5 threshold hid it.
  Fix: socket signature (≥2.2x) before CPU.
- **Loss→socket/delay:** completed workload collapses ≥43% in most
  loss cases (checked before socket churn); low-traffic email loss
  shows socket churn + slight workload fall instead (weak-loss rule).
- **CPU→delay:** currencyservice already runs hot, so CPU stress
  only adds ~50% CPU. Fix: CPU signature bar at +40%, checked late
  because every stressor burns some CPU.
- **Disk→mem (remaining):** in 5/15 RE2-OB disk cases the diskio
  series for the root service is absent from the metrics file; disk
  stress then looks exactly like mem stress (both allocate + burn
  CPU). No metrics-only rule separates them; logs/traces might.

### Measured results (19 Dec 2026, metrics only)

| Suite | Cases | Service top-1 | Fault top-1 | Joint |
|---|---|---|---|---|
| RE2-OB (dev) | 90 | **90/90 (100%)** | **84/90 (93.3%)** | 84/90 |
| RE2-SS (held out) | 90 | 87/90 (96.7%) | 61/90 (67.8%) | 60/90 |
| RE1-OB (held out) | 125 | 114/125 (91.2%) | 61/125 (48.8%) | 56/125 |
| RE1-SS (held out) | 125 | 119/125 (95.2%) | 58/125 (46.4%) | 58/125 |

Before (first version, RE2-OB only): service 87/90, fault 60/90,
joint 57/90. The old formula could not run Sock Shop at all
(hardcoded Online Boutique topology).

Remaining confusions, honestly: RE2-OB disk→mem 5 (missing diskio
series, above) and socket→mem 1. RE2-SS socket→cpu/mem 13 — Sock
Shop socket stress moves CPU/memory more than socket count in many
cases, so the OB-derived signature transfers imperfectly. RE1 fault
typing is weak by construction: no diskio series (disk→cpu 48/50
across RE1 suites) and loss vs delay both present as latency with
near-flat load (loss→delay 47, delay→loss 20). RE1 service
localization stays strong (91–95%) because resource/latency
anomaly still points at the root even when the fault name is
unknowable from the recorded families.

### Caveats (read before quoting)

- Only 5 services per system ever appear as true roots, which makes
  top-1 easier than the headline numbers suggest.
- RE2-OB 100% is the development suite — the held-out numbers
  (91–97% service) are the honest generalization estimate.
- Metrics-only: logs/traces would likely help disk/socket/loss
  typing, especially RE1. That is future work, not a silent omission.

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
