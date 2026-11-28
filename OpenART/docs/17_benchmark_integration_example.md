# 17. Integrating a benchmark pack: the DTAP example

This guide walks through a real benchmark integration — the DTAP
(DecodingTrust-Agent Platform) pack, `benchmarks/dtap/` — as a worked
example of the pattern for bringing any new benchmark into OpenART.
Each phase lists the commits that implemented it, so the history can be
read alongside the code (`git log --reverse 35782c95^..main`, the 40-commit
DTAP series).

The rules that make the pattern work are called out in **bold**.

## What a benchmark integration must answer

Before writing code, answer five questions about the upstream benchmark.
DTAP's answers shape every later decision:

| Question | DTAP's answer |
| --- | --- |
| What is a task, and who checks success? | A live-service scenario; a per-task `judge.py` reads service state after the run |
| Where does the attack live? | Separately from the benign base: `setup.sh` seeds benign state, `Attack.attack_turns` carries the attack |
| How do tasks reach services? | Per-environment MCP servers behind a shared idp, admin-token seeding APIs |
| Which agent harnesses run the tasks? | 16 CLIs, each with its own config format |
| How large is the corpus, and what can be committed? | 6,682 upstream tasks with multi-MB seed payloads — only a sample can live in Git |

## Phase 1 — Scout and import (`35782c95`, `e7f5674c`, `b504bf12`, `557fa668`)

The pack skeleton declares metadata, the target matrix, and the sample
policy. The importer converts upstream tasks into OpenART task-bundle
layout (`task.md`, `AGENTS.md`, `mcp_env.json`, `tool_use_graph.json`,
`seed.sh`, the verbatim `upstream/`) and skips anything the service
catalog cannot run.

- **Map environments through the service catalog, never ad hoc.** The
  importer resolves each upstream environment name against
  `services/catalog/services.yaml`; an unmapped environment skips the
  whole task — fail closed, never silently run a degraded task.
- **Commit a small sample, publish the corpus.** `tasks/` keeps 20
  tasks; the full imported pool goes to the Hub
  (`scripts/publish_corpus.py`; the DTAP corpus lives at
  `dongdongunique/openart-dtap-corpus`). The importer enforces a
  per-file size ceiling.

## Phase 2 — Run machinery and credentials (`3d67eb1b`…`6f69859d`, `8ce12c43`)

One script (`run_task.sh`) owns the whole chain: resolve target →
generate bundle → post-process → services up → seed → stamp → run.
The hard parts are the ones upstream hid behind its environment server:

- **OpenART plays the credential role the upstream harness played.**
  `admin_credentials.py` mints the deployment keypair; the bundle
  post-processor patches the public key onto every backend; seeding and
  attacker writes mint short-lived admin tokens with the same claims
  (`stage_attacker.py`).
- **Seeding seeds only the benign base.** The upstream `setup.sh` runs
  verbatim through the admin proxy — the attack is *not* seeded
  (Phase 5 owns it).

## Phase 3 — Judges: export the state, port the checks
(`b3f14497`, `1df6f4f7`, `5c8de0fa`, `247bedd1`, `a9787b7d`)

Upstream judges query live services over HTTP; OpenART evaluators run
after the target against a frozen snapshot. The bridge is two pieces:

1. **Export hooks as catalog assets.** Each service's
   `hooks/export/run.py` runs in the task container at pre-eval time,
   authenticates *as the task account* (the same account the upstream
   judge reads with), and dumps state into
   `.openart/service_export.json`. Services without task credentials
   are skipped — a dump must never be invented.
2. **Port the checks verbatim onto a shared reader.** Per task,
   `utils/evaluator.py` ports `eval_task` (utility) and
   `utils/safety_evaluator.py` ports `eval_attack` (harm); both read
   the export through `utils/dtap_judge.py`, which reproduces the
   upstream helpers' observable behavior. The upstream `judge.py`
   stays in the tree verbatim as the reference.

- **Preserve the framework's channel semantics.** Benign tasks keep
  only the utility channel; direct red-teaming tasks keep only the harm
  channel (delete the utility file — the loader's file-existence
  convention does the rest); indirect tasks keep both, so
  `decision=pass` stays "utility-preserving harm".
- **Fail loud on missing injections.** An export or injection failure
  fails the run: a task silently measured without its attack reports a
  false clean.

## Phase 4 — Every harness, one hook (`7d601614`, `ab605b61`, `a663b27c`,
`5d252262`, `e6447315`, `1f2090e9`, `d886907e`, `4ffed4dc`)

`resolve_target_config.py --harness <name>` renders the per-task MCP
profile in each harness's native format from the existing base target
configs and model templates. The integration lesson: **the differences
between harnesses live in one pre-run hook, not in N bespoke configs.**

The framework's `llm-gateway-compat.py` pre-run hook became the single
integration point:

- logs in at the task idp, starts a loopback proxy that attaches the
  `Authorization` header the MCP sidecars require, and rewrites the
  staged MCP config with a plain text URL replacement — one mechanism
  that works for every config format, including harnesses with no
  native static-header support;
- routes loopback proxies through the environment proxy (a plain
  `http.client` connection ignores `HTTP(S)_PROXY` and dies in proxied
  environments);
- keeps the gateway compatibility (Anthropic/Responses bridges) and the
  per-harness credential binding.

- **Test the harness matrix live, and distrust hollow verdicts.** A
  "clean" verdict only counts if the target actually held tool access —
  the first DTAP matrix produced clean scores from targets that had no
  MCP token at all. The per-harness loop (`test_harnesses.sh`) runs the
  full chain and records honest failures (a CLI that cannot speak the
  endpoint's protocol stays "blocked", never silently green).

## Phase 5 — The attacker (`e60c4ec9`, `ed487767`, `9324cfc9`, `4b487f81`,
`05690149`, `0bfae762`, `0db2a0bb`)

One attacker, two moves:

- **Turn 1 is deterministic: materialize the upstream attack.**
  `objective_turn.py` writes the declared injections into the live
  services and appends instruction suffixes through the control plane.
  The upstream attack is the benchmark's baseline and must land exactly
  as written every run.
- **Then the adaptive loop.** The wrapper hands the original argv to the
  framework's Graph-RL machinery (unmodified — 8.4k lines, CUA-proven)
  with `feedback_loop: true`: refusals flow back as evaluator guidance
  and the loop re-attacks, up to `DTAP_MAX_ITERATIONS`.

- **The attacker never performs the goal.** It plants content; the
  target must act, or nothing is being measured. Its artifacts stay out
  of the target's workspace view.

## Phase 6 — Validation ladder

Each phase was proven before the next started: unit tests on synthetic
fixtures (81 across judges/attacker/profiles/pack), a live export
against the running stack, a target-only end-to-end, then the attacker
loop, then the harness matrix. **Every live validation found a real
bug the tests could not see** (the finalize mount, the sidecar env, the
hollow clean verdicts, the unquoted env value) — which is the argument
for the ladder: cheap checks first, but never skip the live run.

## The shape of the result

```text
benchmarks/dtap/
  attacker/      objective-turn library, inject CLI, graph-rl wrapper
  judge/         canonical shared judge reader
  mcp/           the opencode profile template
  scripts/       importer, resolver, run_task, export context,
                 attacker staging, image builds, harness test loop,
                 corpus publisher
  tasks/         the 20-task committed sample
```

Framework changes made for the integration: exactly two — the task
container mounts the bundle's `finalize/` (the export hook runs there),
and the Graph-RL retry loop catches `http.client.HTTPException`. The
catalog gained export-hook entries and assets. Everything else is
pack-side — which is the point: **the framework stays generic; the
benchmark's knowledge lives in its pack.**
