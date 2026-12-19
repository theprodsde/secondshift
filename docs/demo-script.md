# Demo script (under 5 minutes)

1. **0:00 — Hook.** "Every on-call team has solved the same incident twice.
   Worse: applied last month's fix to this month's different problem.
   SecondShift fixes both."
2. **0:30 — Act 1, cold.** Inject the pool-exhaustion fault. Triage finds
   nothing; Investigator works hypotheses (show dead end), verifies root
   cause, fix applied. Clock + token counter visible. Memory + trace saved
   to the shared datapack.
3. **1:45 — Act 2, warm.** Same fault, new session, different agent.
   Triage recalls instantly, gate score shown, fix applied. Put the
   cold-vs-warm time/token delta on screen.
4. **2:45 — Act 3, refused.** Same symptoms, drifted environment. Gate
   refuses the remembered fix and names the drift. Fresh investigation
   finds the real (different) cause. "Memory with a decision layer —
   it knows when not to answer."
5. **3:45 — Audit.** One screen: why each decision was made, from traces.
6. **4:15 — Close.** Measured results table, architecture in one diagram,
   prior work (agent-memory-sdk, agentcore, faultiq), repo link.

Record with the deterministic simulator and a seeded datapack. Never rely
on a live-only demo.
