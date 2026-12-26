# ContextCon submission text

Deadline: 17 Jan 2027, 11:59 PM PT = 18 Jan, 1:29 PM IST.
Internal target: 16 Jan IST.

**Title:** SecondShift — on-call agents that never solve the same incident
twice, and never blindly re-apply a stale fix either

**Problem.** Incident memory today is a wiki nobody searches at 3 a.m., or
an agent that replays last month's fix onto this month's different problem.
Both cost the same thing: the second occurrence takes as long as the first —
or worse, the remembered fix makes it longer.

**What we built (Theme 02: Never Solve It Twice).** Three agents — Triage,
Investigator, Fix — each with its own identity, sharing one governed memory:
a Meko datapack. Triage searches shared memory before anything else.
Investigator works a fault graph over the service topology and records
hypotheses, honest dead ends, and the verified root cause. Fix proposes the
remediation, but before reusing a remembered fix it runs a verification
gate — `replay`, `restore`, `verify`, or `none` — with an explainable
score. If the environment has drifted (version, config, related services),
the gate refuses the stale fix, says exactly why, and escalates to fresh
investigation. Every decision is traced, so "why did the agent do that?"
is answerable in under two minutes.

**How Meko is used.** Meko is the shared context layer, not a log sink:
each agent writes under its own identity, incidents are stored as structured
memories with metadata (environment fingerprint, fix, outcome), and recall
feeds the gate's drift comparison. A live write/recall spike passed against
local open-source Meko 1.20261215.0; the local demo runs the identical code
path against an in-memory store behind the same interface, so the demo
never depends on network access. [Update this line after the Meko Cloud
spike repeat.]

**Measured results (not claimed).** Six deterministic faults, cold vs warm
vs drifted: average **81% fewer tokens** on warm runs, identical incidents
replayed **6/6**, drifted incidents refused **6/6**. The Investigator is
also validated on real labeled telemetry — RCAEval, 430 cases across
Online Boutique + Sock Shop: root-cause service top-1 **90/90** on the dev
suite, **91–97%** on held-out suites, fault type 84/90 dev (weaker where
the metrics lack diskio/socket series — caveats documented in the repo).
Shared memory can be seeded with 28 curated real postmortems; the gate caps
foreign historical fixes at `verify`, never blind replay. 88 tests, CI
green, hardened Meko client (https-only with API key, redirects refused,
response cap).

**Prior work.** Built on agent-memory-sdk (memory with a decision layer:
replay/restore/verify/none), agentcore (checkpointed incident triage), and
faultiq (fault detection over a service graph) — all public under
github.com/theprodsde.

**Try it.** `PYTHONPATH=src python3 -m secondshift demo` — no dependencies.
Then `bench`, `dashboard`, `seed`.

## Fresh-clone test (2026-12-26)

Tested the tracked tree at HEAD `8703ef5` extracted clean to a temp dir —
the same files a fresh clone gets; a network clone was not possible from
that session, so re-run once from a real clone before submitting.

- `demo` — cold 7 steps/~5800 tokens → warm 2 steps/~1000 (**83% fewer**)
  → drifted refused (`gate=none`, drift named) and investigated fresh
- `bench --markdown` — avg warm saving **81%**, identical replayed **6/6**,
  drifted refused **6/6**
- `unittest` — **88 tests OK**
- `dashboard --out` — static console generated (56 KB, no external assets)
- `seed` — 28 postmortem memories seeded, gate caps foreign fixes at `verify`
