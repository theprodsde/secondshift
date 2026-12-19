# Git workflow

Solo hackathon build, kept simple but disciplined — judges read repos.

## Branches

- `main` — always demoable. CI must be green.
- Feature branches: `feat/<slug>`, `fix/<slug>`, `docs/<slug>`
  (e.g. `feat/meko-store`, `fix/gate-drift-scoring`).

## Flow

1. Branch from `main`.
2. Small, focused commits. Imperative subject, body explains why:
   `Add Meko-backed memory store` — not `updates`.
3. Open a PR into `main`; fill in the template (what, demo impact, checklist).
4. CI runs on every PR: byte-compile, unit tests on Python 3.10–3.12,
   and a demo smoke test asserting cold → warm → refused all occur.
5. Merge only when CI is green. Squash-merge feature branches so `main`
   history reads as a story.
6. Delete the branch after merge.

## Rules

- Never commit secrets: `.env` is gitignored; `.env.example` holds names only.
- The demo must stay deterministic — no live-only paths in `main`.
- Tag milestones: `v0.1-skeleton`, `v0.2-meko`, `v1.0-submission`.
