# SecondShift

[![CI](https://github.com/theprodsde/secondshift/actions/workflows/ci.yml/badge.svg)](https://github.com/theprodsde/secondshift/actions/workflows/ci.yml)

**On-call agents that never solve the same incident twice — and never blindly
re-apply a stale fix either.**

SecondShift is a multi-agent incident-response system built for
[ContextCon](https://www.hackerearth.com/lp/challenges/contextcon)
(Yugabyte), Theme 02: *Never Solve It Twice*.

Three agents share one governed memory (a Meko datapack):

1. **Triage** — receives an alert, searches shared memory first, and
   classifies the incident as known, variant, or new.
2. **Investigator** — for new or variant incidents, works a fault graph over
   the service topology and records hypotheses, dead ends, and the verified
   root cause.
3. **Fix** — proposes the remediation. Before reusing a remembered fix it
   runs a **verification gate** that returns one of four outcomes —
   `replay`, `restore`, `verify`, or `none` — with an explainable score.
   If the environment has drifted, the gate refuses the stale fix, says why,
   and escalates to fresh investigation.

Every decision is traced, so "why did the agent do that?" is answerable in
under two minutes. Every run logs time and token estimates, so the
cold-vs-warm improvement is measured, not claimed.

## The demo in three acts

1. **Cold** — a fault is injected; agents investigate from scratch.
2. **Warm** — the same fault returns; triage recalls it, the gate passes,
   the fix lands in a fraction of the time and tokens.
3. **Refused** — same symptoms, different cause. The gate catches the
   environment drift, refuses the remembered fix, and investigates fresh.

## Quick start (local demo, no dependencies)

```bash
cd secondshift
PYTHONPATH=src python3 -m secondshift demo            # in-memory store
PYTHONPATH=src python3 -m secondshift -v demo         # with library logs (or SECONDSHIFT_LOG_LEVEL=DEBUG)
PYTHONPATH=src python3 -m secondshift demo --store meko  # real Meko datapack (env config)
PYTHONPATH=src python3 -m secondshift bench           # cold vs warm vs drifted, all faults
PYTHONPATH=src python3 -m secondshift bench --markdown # submission-ready results table
PYTHONPATH=src python3 -m secondshift demo --trace-out trace.json  # audit trace JSON
PYTHONPATH=src python3 -m secondshift dashboard       # ops console at 127.0.0.1:8765
PYTHONPATH=src python3 -m secondshift dashboard --out dashboard.html  # static export
PYTHONPATH=src python3 -m secondshift seed            # seed memory with 28 real postmortems
python3 scripts/download_rcaeval.py                   # fetch RCAEval metrics (add --suite re1ob/re2ss/re1ss for held-out)
PYTHONPATH=src python3 -m secondshift rcaeval --data data/rcaeval  # validate on real telemetry
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

The local demo uses an in-memory store behind the same interface as the
Meko-backed store, so development never blocks on external access. The
submitted build uses Meko as the shared context layer.

## Layout

```
src/secondshift/
  models.py     Incident, memory record, gate decision, run metrics
  simulator.py  Deterministic fault scenarios + telemetry (6 faults, drifted variants)
  faultgraph.py Service topology + hypothesis catalog the Investigator walks
  bench.py      Cold/warm/drifted benchmark + gate outcome summary
  trace.py      Structured audit trace per run (JSON; feeds dashboard)
  dashboard.py  Zero-build ops console (stdlib HTML/SVG, no external assets)
  memory.py     MemoryStore protocol, in-memory store, Meko-backed store
  meko.py       Dependency-free Meko MCP client
  serialization.py  Incident record <-> Meko memory text + metadata
  gate.py       Verification gate: classified drift, staleness, conflicts
  agents.py     Triage, Investigator, Fix agents (own agent_id per role on Meko)
  rcaeval.py    RCAEval adapter: real labeled telemetry validation (OB + Sock Shop)
  seedpack.py   Real-postmortem seed pack loader (data/seedpack/)
  cli.py        `python -m secondshift demo|bench|spike|dashboard|rcaeval|seed`
tests/          Gate and end-to-end demo tests (stdlib unittest)
docs/           Architecture, demo script, data sources, submission checklist
```

## Status

Core loop, gate hardening, and dashboard built (19 Dec 2026, ahead of
the 22 Dec–11 Jan milestones): three agents with distinct identities
sharing one memory, a fault-graph Investigator that tests hypotheses
against telemetry and records honest dead ends, six deterministic
faults, a hardened verification gate (classified partial/compound
drift, stale-memory and low-confidence caps, conflicting-memory
refusal), a structured JSON audit trace per run, and a zero-build ops
console. Benchmark: ~81% average warm token saving, identical
incidents replayed 6/6, drifted incidents refused 6/6. The
Investigator is also validated on real labeled telemetry: RCAEval
430 cases across Online Boutique + Sock Shop, root-cause service
top-1 **90/90 on RE2-OB, 87–119 per held-out suite (91–97%)**,
fault type 84/90 RE2-OB (weaker on RE1, whose metrics lack
diskio/socket series) — full table and caveats in
`docs/data-sources.md` — and shared
memory can be seeded with 28 curated real postmortems
(`python -m secondshift seed`; the gate caps foreign historical
fixes at `verify`).
Meko write/recall spike **passed live** against local open-source Meko
1.20261215.0; see `docs/meko-spike.md`. Roadmap to the 17 Jan 2027
ContextCon deadline is in `docs/submission-checklist.md`.

## Prior work this builds on

- [agent-memory-sdk](https://github.com/theprodsde/agent-memory-sdk) — memory
  with a decision layer: replay, restore, verify, or none.
- [agentcore](https://github.com/theprodsde/agentcore) — incident triage with
  checkpointed resume and episodic memory.
- [faultiq](https://github.com/theprodsde/faultiq) — fault detection and
  root-cause analysis over a service graph.

Built by [TheProdSDE](https://theprodsde.github.io).

## License

MIT — see [LICENSE](LICENSE).
