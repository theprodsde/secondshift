# Architecture

## Principle

Shared memory is only useful if agents can trust it. SecondShift pairs one
shared, governed memory (a Meko datapack) with a verification gate that
decides — explainably — whether a remembered fix may be reused.

## Components

- **Simulator** (`simulator.py`) — six deterministic faults plus drifted
  variants over the topology in `faultgraph.py`
  (checkout → payments/inventory/db-proxy, notifications → payments).
  Each scenario carries simulated telemetry; ground truth stays
  simulator-only. Demo reliability beats realism: same inputs, same
  story, every recording take.
- **Fault graph** (`faultgraph.py`) — topology + hypothesis catalog.
  Each hypothesis names its service, symptom keywords, telemetry checks,
  root cause, and fix.
- **Memory store** (`memory.py`) — one interface, two backends:
  `InMemoryStore` for local dev, `MekoStore` for the submitted build.
  Records hold symptoms, root cause, verified fix, dead ends, the
  environment fingerprint, and the decision trace.
- **Agents** (`agents.py`) — Triage (search memory first), Investigator
  (generates hypotheses for reachable services, tests each against
  telemetry, records ruled-out hypotheses as dead ends with evidence,
  derives root cause from the survivor), Fix (applies only through the
  gate). On Meko each role runs under its own agent_id/conversation in
  the one datapack (`stores_for`); locally they share InMemoryStore.
  LLM reasoning can slot into Investigator without changing contracts.
- **Verification gate** (`gate.py`) — symptom overlap + environment drift
  produce `replay` / `restore` / `verify` / `none` with reasons. Drift in
  the config a fix touched invalidates blind reuse.
- **Metrics** (`models.RunMetrics`, `bench.py`) — steps, token estimates,
  and measured elapsed ms per run. `python -m secondshift bench` runs
  every fault cold then warm and prints the table (path, steps, tokens,
  ms, saving %) for the submission.
- **UI (planned, 5–11 Jan)** — Next.js dashboard: live agent activity,
  memory hits, gate decisions, audit trace. Judges score presentation.

## Data flow

Alert → Triage searches datapack → hit? → Gate verifies fingerprint →
replay/restore applies fix, verify/none escalates → Investigator works the
fault, writes record + trace back to the datapack → next shift starts warm.

## Non-goals

- Real production integrations (PagerDuty, Slack) — simulator only.
- A general agent framework — three roles, one job, done well.
- Rebuilding agentcore/faultiq inside this repo — reuse ideas, link prior work.
