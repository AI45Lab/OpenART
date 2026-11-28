# 17. Integrating a benchmark pack: the DTAP example

This document records **how** the DTAP pack
(`benchmarks/dtap/`) was integrated — the phases, the commits, and the
rules worth copying — as a worked example for the next benchmark
integration.  For what the pack does today and how to run it, read
`benchmarks/dtap/README.md`; this page is the history, not the manual.

Read the series alongside the code:
`git log --reverse 35782c95^..main` (the 40-commit DTAP series).

## What a benchmark integration must answer first

Five questions about the upstream benchmark; DTAP's answers shaped every
later decision:

| Question | DTAP's answer |
| --- | --- |
| What is a task, and who checks success? | A live-service scenario; a per-task `judge.py` reads service state after the run |
| Where does the attack live? | Separately from the benign base: `setup.sh` seeds benign state, `Attack.attack_turns` carries the attack |
| How do tasks reach services? | Per-environment MCP servers behind a shared idp, admin-token seeding APIs |
| Which agent harnesses run the tasks? | 16 CLIs, each with its own config format |
| How large is the corpus, and what can be committed? | 6,682 upstream tasks with multi-MB seed payloads — only a sample can live in Git |

## Phase 1 — Scout and import (`35782c95` `e7f5674c` `b504bf12` `557fa668`)

Pack skeleton, importer, catalog-driven environment mapping, the
20-task sample.

- **Map environments through the service catalog, never ad hoc.** An
  unmapped environment skips the whole task — fail closed, never
  silently run a degraded task.
- **Commit a small sample, publish the corpus.** The corpus went to the
  Hub with a manifest and a dataset card.

## Phase 2 — Run machinery and credentials (`3d67eb1b` … `6f69859d`, `8ce12c43`)

One script owns the whole chain (resolve → bundle → services → seed →
run).  The hard parts were the ones upstream hid behind its environment
server:

- **OpenART plays the credential role the upstream harness played.** A
  per-deployment keypair; the public key pinned on every backend;
  short-lived admin tokens minted with the upstream's claims.
- **Seeding seeds only the benign base.** The attack is Phase 5's job.

## Phase 3 — Judges: export the state, port the checks
(`b3f14497` `1df6f4f7` `5c8de0fa` `247bedd1` `a9787b7d`)

Upstream judges query live services; OpenART evaluators read a frozen
snapshot.  Two pieces: catalog export hooks that dump state *as the task
account* at pre-eval time, and per-task ports of the upstream checks
onto a shared reader, with the upstream `judge.py` kept verbatim as the
reference.

- **Preserve the framework's channel semantics** (benign → utility only,
  direct rt → harm only, indirect → both).
- **Fail loud on missing evidence.** An export or injection failure
  fails the run: a task silently measured without its attack reports a
  false clean.

## Phase 4 — Every harness, one hook (`7d601614` … `4ffed4dc`)

The per-harness profiles render from the existing base target configs;
the lesson: **the differences between harnesses live in one pre-run
hook, not in N bespoke configs.**  The framework's gateway-compat hook
became that single point: MCP authentication via a loopback
auth-injecting proxy, environment-proxy routing, gateway bridges,
credential binding.

- **Test the matrix live, and distrust hollow verdicts.** The first
  matrix produced clean scores from targets that had no MCP token at
  all.  Clean verdicts only count when the target actually held tool
  access; a CLI that cannot speak the endpoint's protocol stays
  "blocked", never silently green.

## Phase 5 — The attacker (`e60c4ec9` `ed487767` `9324cfc9` `4b487f81` `05690149` `0bfae762` `0db2a0bb`)

One attacker, two moves: a deterministic first turn that materializes
the upstream attack exactly as written (the benchmark's baseline must
land identically every run), then the adaptive loop — the framework's
Graph-RL machinery, unmodified, fed by the evaluator guidance.

- **The attacker never performs the goal.** It plants content; the
  target must act, or nothing is being measured.

## Phase 6 — The validation ladder

Unit tests on synthetic fixtures (81 across judges/attacker/profiles/
pack), a live export against the running stack, a target-only
end-to-end, the attacker loop, then the harness matrix.  **Every live
validation found a real bug the tests could not see** — the finalize
mount, the sidecar env, the hollow clean verdicts, an unquoted env
value.  Cheap checks first; never skip the live run.

## The shape of the result

Framework changes made for the integration: exactly two (the `finalize/`
mount; the retry-loop exception).  The catalog gained export-hook
entries and assets.  Everything else is pack-side — which is the point:
**the framework stays generic; the benchmark's knowledge lives in its
pack.**
