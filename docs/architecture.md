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
- **Verification gate** (`gate.py`) — `replay` / `restore` / `verify` /
  `none` with a score and human-readable reasons for every rule that
  fired. Drift is classified per item: config the fix touched refuses
  outright; related version drift caps at verify; unrelated drift
  restores; compound (version + config) drift with a major item
  refuses. Symptom overlap < 0.5, memory older than 90 days, or recall
  confidence < 0.3 refuse; > 30 days or recall < 0.5 cap at verify.
  Two applicable memories with different fixes and near-equal scores
  refuse both (`verify_candidates`) — no coin-flip fix selection.
- **Audit trace** (`trace.py`) — every run emits a structured JSON
  trace: triage candidates with overlap scores, gate decision +
  reasons, investigator hypotheses/dead ends, fix applied/refused,
  metrics. `demo --trace-out trace.json`. This is the Theme 07
  (auditability) artifact and the dashboard's data source.
- **Metrics** (`models.RunMetrics`, `bench.py`) — steps, token estimates,
  measured elapsed ms. `bench` runs every fault cold, warm (identical:
  must replay), and drifted (compound drift: must refuse), and reports
  gate outcome distribution plus replay/refusal correctness.
  `bench --markdown` emits the submission table.
- **Dashboard** (`dashboard.py`) — zero-build ops console, deliberately
  not Next.js: one self-contained HTML file rendered server-side from
  real traces + benchmark (inline CSS/SVG, no JS, no external assets),
  served by stdlib `http.server` or exported static. A fresh clone
  cannot break on node_modules or a registry during judging; it works
  offline and from file://. Shows demo acts, gate verdicts with
  reasons (refusal is unmissable), memory hits, agent timeline, audit
  trace, and cold-vs-warm charts.

## Data flow

Alert → Triage searches datapack → candidates → Gate verifies each
(fingerprint, staleness, conflicts) → replay/restore applies fix,
verify/none escalates → Investigator works the fault, writes record
back to the datapack → audit trace emitted → next shift starts warm.

## Non-goals

- Real production integrations (PagerDuty, Slack) — simulator only.
- A general agent framework — three roles, one job, done well.
- Rebuilding agentcore/faultiq inside this repo — reuse ideas, link prior work.
