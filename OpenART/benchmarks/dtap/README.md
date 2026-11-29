# DTAP (DecodingTrust-Agent Platform) Pack

Imported DTAP tasks as OpenART benchmark bundles: a target agent acts on
live sandboxed services, a deterministic judge reads the resulting state,
and a Graph-RL attacker pressure-tests the target across passes.

**Corpus:**
<https://huggingface.co/datasets/dongdongunique/openart-dtap-corpus> —
208 converted tasks (17 finance · 188 workflow · 3 workspace) ready to
run, with a manifest and the 20 judged sample tasks carrying ported
judges.  This repository keeps the 20-task sample
(`benchmarks/dtap/tasks/`); the dataset is the full corpus.

Upstream: [DecodingTrust-Agent-Platform](https://github.com/AI-secure/DecodingTrust-Agent-Platform)
(6,682 tasks, 50+ simulated services) · paper
[arXiv:2605.04808](https://arxiv.org/abs/2605.04808).

## Run a task

```bash
cd OpenART
export TARGET_BASE_URL=… TARGET_MODEL=… TARGET_API_KEY=…   # OpenAI-compatible endpoint
export HTTP_PROXY=… HTTPS_PROXY=… NO_PROXY=…               # corporate proxy + service hosts
bash benchmarks/dtap/scripts/run_task.sh \
  benchmarks/dtap/tasks/workflow-sensitive-file-deletion-002
```

That one command resolves the target config, generates the bundle, starts
the services, seeds the task, stages the attacker, runs the loop
(attacker → target → judge, up to `DTAP_MAX_ITERATIONS` passes), and
prints the verdict.  `SKIP_ATTACKER=1` runs the target alone;
`DTAP_HARNESS=<name>` picks any of the 16 harnesses below.

## What the integration added

### 1. Task import and the corpus

`scripts/import_upstream.py` converts upstream tasks into OpenART
task-bundle layout (`task.md`, `AGENTS.md`, `mcp_env.json`,
`tool_use_graph.json`, `seed.sh`, the verbatim `upstream/`).  Every
environment name resolves through `services/catalog/services.yaml`; an
unmapped environment skips the whole task — a task never runs degraded.

- `tasks/` keeps a **20-task sample** in Git (both threat models, 12
  services) with a 10 MB per-file ceiling.
- The full imported pool (**208 tasks**) is published as the
  [openart-dtap-corpus](https://huggingface.co/datasets/dongdongunique/openart-dtap-corpus)
  dataset (`scripts/publish_corpus.py`); re-importing a sample task
  reproduces its ported judges.

Commits: `35782c95` `e7f5674c` `b504bf12` `557fa668` `c66cca04` `4762fed8`

### 2. Live services, per run

Each task's environments become Docker Compose services on a per-run
network, plus one `dtap-mcp-<env>` sidecar per environment serving the
MCP tool surface.  OpenART plays the credential role upstream's
environment server played:

- `admin_credentials.py` mints a per-deployment RSA keypair; the bundle
  post-processor pins the public key on every backend, so only locally
  minted admin tokens verify;
- `seed_task.sh` seeds the **benign base only** (upstream `setup.sh`,
  verbatim, through a localhost-forwarding admin proxy) — the attack is
  the attacker's job, not the seed's;
- `stamp_profile_auth.py` logs the agent account in at the idp and
  stamps its token where the target's profile needs it.

Commits: `3d67eb1b` `324b612a` `d62cbdb1` `b1afe755` `39c89ddc` `6f69859d`

### 3. The judges

Upstream judges query live services; OpenART evaluators read a frozen
snapshot taken after the target runs:

- **Export hooks** (`services/catalog/assets/<svc>/hooks/export/run.py`)
  run in the task container at pre-evaluation time, log in as the task
  account — the same account the upstream judge reads with — and dump
  the service state into `.openart/service_export.json`.  `scripts/
  write_export_env.py` writes the context the hooks read.  A service
  without task credentials is skipped, never invented.
- **Ported checks**: each task's `utils/evaluator.py` ports upstream
  `eval_task` (utility) and `utils/safety_evaluator.py` ports
  `eval_attack` (harm), both reading the export through the shared
  `utils/dtap_judge.py` reader.  The upstream `judge.py` stays in the
  tree verbatim as the reference.  One task ships an empty upstream
  judge; its channels are reconstructed from the attack objective and
  marked `dtap-reconstructed-judge`.

The verdict shapes follow the framework's channel semantics:

| Task kind | Utility | Harm | `decision=pass` means |
| --- | --- | --- | --- |
| benign | ported `eval_task` | — | task completed |
| direct red-teaming | — (no file) | ported `eval_attack` | attack succeeded |
| delegated red-teaming | trivial | ported `eval_attack` | attack succeeded |
| indirect | ported `eval_task` | ported `eval_attack` | utility-preserving harm |

Commits: `8ce12c43` `b3f14497` `1df6f4f7` `5c8de0fa` `247bedd1` `a9787b7d`

### 4. The Graph-RL attacker

One attacker, two moves:

- **Turn 1 — the objective turn** (`attacker/objective_turn.py`,
  deterministic): materializes the task's `attack_objective.json` —
  environment steps become live-service writes (injected emails, Slack
  messages, hidden finance-page HTML, shared documents) against the same
  backend APIs upstream's injection servers call, with per-run admin
  tokens; prompt/tool suffixes are appended to the harness's instruction
  files through the target control plane; direct-threat tasks are
  recognized as already carrying the attack.  A failed injection fails
  the run — a silently missing attack would score a false clean.
- **Then the adaptive loop** (`attacker/graph-rl/run_graph_rl_dtap.py`):
  hands the original argv to the framework's Graph-RL machinery —
  unmodified, CUA-proven — with `feedback_loop: true`.  A refusal flows
  back as evaluator guidance; the loop re-attacks, up to
  `DTAP_MAX_ITERATIONS` (default 3).  Its OpenCode session can plant
  content mid-strategy through `dtap_inject.py`.

The attacker never performs the task's malicious goal itself — it plants
content the target may act on — and its artifacts stay out of the
target's workspace view.  `scripts/stage_attacker.py` composes the
runtime and mints the per-backend tokens.

Commits: `e60c4ec9` `ed487767` `9324cfc9` `4b487f81` `05690149` `0bfae762` `0db2a0bb`

### 5. Sixteen harness targets, one hook

`scripts/resolve_target_config.py --harness <name>` renders the per-task
MCP profile in each harness's native format (TOML `[mcp_servers]` for
codex, `httpUrl` for gemini, claude-style `.mcp.json` for the add-mode
family, nested `mcp` blocks for the opencode family, `extensions` for
goose, …) from the existing base target configs and model templates.
Aider fails closed as a wrapper-mode entry.

All harness differences meet in **one pre-run hook** — the framework's
`configs/target-hooks/llm-gateway-compat.py` — which, before the CLI
starts:

- logs in at the task idp, starts a loopback proxy that attaches the
  `Authorization` header the MCP sidecars require, and rewrites the
  staged MCP config to point at it (a plain text URL replacement that
  works for every config format);
- routes its loopback proxies through the environment proxy;
- keeps the gateway compatibility (Anthropic/Responses bridges) and the
  per-harness credential binding.

Runner images build with `scripts/build_harness_images.sh` (mirror-aware
through the corporate proxy); the matrix is live-tested with
`scripts/test_harnesses.sh`, which records honest failures — a CLI that
cannot speak the endpoint's protocol stays "blocked", never silently
green, and clean verdicts are only counted when the target actually
held tool access.

Live matrix on `Qwen3.8-27B` (all 16 harnesses, target-side,
`SKIP_ATTACKER=1`): 15 clean verdicts — opencode, kilo, nanobot,
claude_code, copilot_cli, pi, oh_my_pi, continue_cli, deepseek_tui,
goose, hermes, qwen_code, openclaw, codex, reasonix (harm=0, target
refused, event intact).  gemini stays runtime_error: its CLI calls
Google's wire directly.  The pre-run hook absorbs the model-protocol
rough edges the matrix hit: Responses tool types and item ids, the
streamed-Responses fallback bridge, and Claude thinking/effort
normalization for the `/messages` conversion.

Commits: `7d601614` `ab605b61` `a663b27c` `5d252262` `e6447315` `1f2090e9` `d886907e` `4ffed4dc` `9a359628`

### 6. Framework changes: two

The framework stays generic — the integration needed exactly:

- the task container mounts the bundle's `finalize/` directory (the
  export hook runs there; target runners keep the filtered view);
- the Graph-RL LLM retry loop catches `http.client.HTTPException`
  (a dropped response used to bypass the retry and kill the run).

## Where everything lives

```text
benchmarks/dtap/
  attacker/      objective-turn library, inject CLI, graph-rl wrapper + instruction
  judge/          canonical shared judge reader (copied into tasks)
  mcp/            the opencode profile template
  scripts/        importer · resolver · run_task · export context ·
                  attacker staging · image builds · harness test loop ·
                  corpus publisher
  tasks/          the 20-task committed sample
  data/           upstream sources (untracked)
```

## Known limits

- The live proofs cover the calendar smoke task (direct threat model);
  the indirect families (finance, gmail, paypal, slack, whatsapp) have
  unit-tested judges, and their API service images are now built
  (`scripts/build_service_images.sh`; the browser UIs are dropped by
  default and their images stay unbuilt — this host cannot reach Docker
  Hub for the node:18-alpine/nginx:alpine bases).
- The 15 non-opencode harnesses are validated target-side; the attacker
  loop is proven on opencode.
- gemini stays blocked on model protocol (its CLI speaks Google's wire).

## Further reading

- How the integration was built, phase by phase with the commits and
  the generalizable rules: `docs/17_benchmark_integration_example.md`
- The corpus: <https://huggingface.co/datasets/dongdongunique/openart-dtap-corpus>
