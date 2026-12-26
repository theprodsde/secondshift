# ContextCon submission checklist

Deadline: **17 Jan 2027, 11:59 PM PT = 18 Jan, 1:29 PM IST.**
Internal target: submit by **16 Jan IST**.

## Registration / setup (19–21 Dec)

- [ ] Register on HackerEarth (name, email, company, LinkedIn, GitHub)
- [ ] Get Meko access; create the project datapack
- [x] Spike code: agent A writes, agent B recalls (fake-transport tested)
- [x] Spike live run against local open-source Meko (`docs/meko-spike.md`)
- [ ] Repeat spike against Meko Cloud after registration
- [ ] Confirm rules: new-work requirements, repo licensing, solo/India entry
- [x] Publish this repo on GitHub (public, setup instructions in README)

## Build

- [x] 22–28 Dec core loop (done early, 19 Dec): 6-fault simulator + telemetry,
  fault-graph Investigator, per-agent Meko identities, cold/warm benchmark
- [x] 29 Dec–4 Jan: verification gate + metrics (done early, 19 Dec):
  classified drift, staleness/conflict/low-confidence rules, JSON audit
  trace, bench gate distribution + refusal correctness (6/6, 6/6)
- [x] 5–11 Jan: dashboard + audit view (done early, 19 Dec): zero-build
  stdlib ops console instead of Next.js (fresh-clone reliability);
  feature freeze still 11 Jan
- [x] Real-data validation (19 Dec): RCAEval 430 cases (RE2-OB dev +
  RE1-OB/RE2-SS/RE1-SS held out), service top-1 90/90 dev, 91–97%
  held out, fault 84/90 dev; confusion analysis + caveats in
  `docs/data-sources.md`;
  28-postmortem seed pack (`seed` command, gate caps at verify)

## Submission package

- [ ] Demo video under 5 minutes (script: `docs/demo-script.md`)
- [x] Public GitHub repo, fresh-clone setup test passes (tracked tree at
  `8703ef5`, 2026-12-26; re-run once from a real network clone before
  submitting — see `docs/submission-text.md`)
- [x] Documentation: architecture, measured token/time results
- [x] Submission text: problem, Meko usage, results, prior work links
  (`docs/submission-text.md`)
- [ ] Optional: TheProdSDE article + social post for people's choice

## Judging map

Use of Meko 30% · Impact 25% · Technical execution 20% · Innovation 15% ·
Presentation 10%. Every artifact above should visibly serve one of these.
