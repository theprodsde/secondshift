# Meko write/recall spike

Goal: prove one agent can write an incident memory to a Meko datapack and a
different agent, in a different process, can recall it with the environment
fingerprint intact. This is the go/no-go for the whole ContextCon build.

## What is built

- `src/secondshift/meko.py` — dependency-free MCP client (streamable HTTP,
  JSON-RPC): `initialize`, `conversation_create`, `datapack_list`,
  `memory_add`, `memory_search`. Live Meko rejects every memory call
  without a `conversation_id` it issued, so each agent creates (or, via a
  stable `session_id`, reconnects to) its own conversation first.
- `src/secondshift/serialization.py` — incident record ⇄ memory text +
  metadata. Search matches the text; metadata reconstructs the record
  exactly, including the environment fingerprint the gate needs.
- `MekoStore` in `memory.py` — same interface as `InMemoryStore`, with a
  distinct `agent_id` per role (`with_agent(...)`).
- `tests/test_meko.py` — the full write→recall flow against a fake server
  speaking Meko's MCP shapes. Runs in CI.

## Running it live

Needs a Meko endpoint: Meko Cloud (after registration, with an API key) or
a local open-source Meko (its client token from `meko token` goes in
`MEKO_API_KEY` the same way). Configuration via environment:

```bash
export MEKO_ENDPOINT=<MCP URL>        # required
export MEKO_API_KEY=<key>             # Meko Cloud only
export MEKO_DATAPACK_ID=<id>          # optional; blank = default datapack

PYTHONPATH=src python3 -m secondshift spike --write    # investigator writes
PYTHONPATH=src python3 -m secondshift spike --recall   # triage recalls, new process
```

Success prints `SPIKE OK` with the recalled root cause, verified fix, and
environment fingerprint.

## Status

**Live spike passed 19 Dec 2026** against local open-source Meko
1.20261215.0 (official `yugabyte/meko` release, checksum-verified, no
cloud account): investigator wrote INC-A in one process, triage recalled
it in a separate process — root cause, verified fix, and environment
fingerprint intact (`SPIKE OK`). The live run caught a real bug the fake
transport had missed: Meko requires a `conversation_create`-issued
`conversation_id` on every call; fixed, and the fake server now enforces
the same rule in CI. Remaining: repeat against Meko Cloud once
registration is done, to prove the hosted datapack path too.
