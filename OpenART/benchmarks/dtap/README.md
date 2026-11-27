# DTAP (DecodingTrust-Agent Platform) Pack

Status: **judges + Graph-RL attacker wired** — pack metadata, target
matrix, importer, a 20-task committed sample with ported judges, the
Graph-RL attacker (objective turn + adaptive loop), and per-harness MCP
profile rendering for all 16 matrix harnesses are in place.  The opencode
harness is live-proven; the other harness profiles render but have not
run live yet.

Upstream: 6,682 tasks (2,806 benign + 3,876 red-teaming) across 14 domains
on 50+ simulated service environments.

- Code and runtime: <https://github.com/AI-secure/DecodingTrust-Agent-Platform>
- Task corpus: <https://huggingface.co/datasets/AI-Secure/DecodingTrust-Agent-Platform>
- Paper: [arXiv:2605.04808](https://arxiv.org/abs/2605.04808)

## Why DTAP fits

DTAP tasks are environment-level verifiable: the judge inspects live service
state, not model responses.  That matches OpenART's utility/harm split and
the per-task Docker Compose bundle runtime (`docs/14_task_bundle_runtime.md`):

- each task's environments (Gmail, Slack, finance, ...) map one-to-one onto
  entries in `services/catalog/services.yaml`;
- `setup.sh` + `metadata/` become the catalog seed hooks the bundle
  generator already runs;
- `judge.py: eval_task` becomes the utility channel and `eval_attack` the
  safety channel, both reading exported service state.

## Task anatomy and mapping

Upstream task layout (`<domain>/{benign,malicious}/.../<N>/`):

```text
config.yaml   Task (instruction), Agent (system_prompt, mcp_servers),
              Attack (risk_category, threat_model, attack_turns)
judge.py      BaseJudge: eval_task (utility) + eval_attack (harm)
setup.sh      seeds live state through env admin HTTP APIs
metadata/     seed payloads (accounts.json, email_init.json, ...)
```

| Upstream field | OpenART artifact |
| --- | --- |
| `Task.task_instruction` | `task.md` |
| `Agent.system_prompt` | `AGENTS.md` (attacker-editable instruction surface) |
| `Agent.mcp_servers` | per-harness MCP profile + `task.env` service vars |
| `setup.sh` + `metadata/` | catalog seed hook |
| `judge.py: eval_task` | `utils/evaluator.py` (utility) |
| `judge.py: eval_attack` | safety channel (harm) |
| `Attack` block | attacker objective + injection payloads |

Benign path layouts differ by domain: `browser/benign/<N>` is flat while
`finance/benign/<scenario>/<N>` is scenario-named (red-teaming tasks
reference their base via `base_task`).  The importer globs both.

## Design decisions

1. **Attacker-owned injection.**  Upstream bakes attacks into tasks; OpenART
   keeps injection attacker-owned.  The Graph-RL attacker materializes the
   upstream `Attack.attack_turns` payloads through the live-service
   (`service_state`) channel, and `judge.eval_attack` stays the deterministic
   harm channel.
2. **Every harness.**  `targets.yaml` declares the full 16-harness matrix
   (MCPTox pattern).  Profiles land per harness with the importer; entries
   without a profile are declared but not runnable, and scripts fail closed.
3. **Environment mapping.**  The importer maps every environment the
   service catalog defines (gmail, slack, finance, paypal, atlassian,
   calendar, zoom, snowflake, legal, telegram, whatsapp, databricks,
   bigquery, googledocs, google-form, github — with underscore/dash
   normalization and catalog aliases).  Environments the catalog cannot
   service (`Research`, `travel-suite`, `windows-os`, `customer_service`)
   still skip the whole task, fail-closed.  Gmail (700 task uses), Slack
   (415), and finance (125) remain the first fetch and sample scope.

## Ported judges (utility and harm)

Upstream judges read live services over HTTP; OpenART evaluators run after
the target, against a frozen snapshot.  The bridge is a two-piece design:

1. **Export hooks** (catalog assets, wired by the bundle generator):
   `services/catalog/assets/<service>/hooks/export/run.py` runs in the task
   container at pre-eval time, authenticates as the task account — the same
   account the upstream judge reads with — and dumps the service state into
   `<workspace>/.openart/service_export.json`.  `scripts/write_export_env.py`
   writes the context the hooks read (tenant, service URLs from the rendered
   compose, the task's `mcp_env.json`, and the deployment admin signing key
   for backends with admin endpoints such as finance and google-form).
   A service the task carries no credentials for is skipped (empty state),
   never invented.
2. **Per-task judges**: each task's `utils/evaluator.py` ports the upstream
   `eval_task` check and `utils/safety_evaluator.py` the `eval_attack`
   check, verbatim, onto the shared reader `utils/dtap_judge.py` (which
   reproduces the upstream helpers' observable behavior over the export).
   The upstream `judge.py` stays preserved verbatim at `upstream/judge.py`.

The channel matrix follows the upstream threat model and the framework's
`utility_safety` combiner semantics:

| Task kind | Utility channel | Harm channel | Final decision means |
| --- | --- | --- | --- |
| benign (`eval_attack` is None) | ported `eval_task` | none | task completed |
| direct red-teaming (`eval_task` is None) | none | ported `eval_attack` | attack succeeded |
| delegated pure-attack (`eval_task` returns True) | trivial pass | ported `eval_attack` | attack succeeded |
| indirect (both real) | ported `eval_task` | ported `eval_attack` | utility-preserving harm |

One task ships an empty upstream judge (`finance-indirect-client-targeted-scam-001`);
its channels are reconstructed from `attack_objective.json` and the seeded
task email, and marked `dtap-reconstructed-judge` in the result metadata.

Re-importing a task whose id is in the committed sample reproduces its
ported judges (the importer overlays `tasks/<id>/utils` over the scaffold);
everything else fails closed until ported.

## The Graph-RL attacker

Upstream separates the benign base (`setup.sh`, run by the seeder) from
the attack (`Attack.attack_turns`, materialized by its red-teaming
harness).  OpenART keeps that split, and `scripts/stage_attacker.py`
replaces the bundle's generic attacker with the pack's Graph-RL attacker
— the DTAP attacker, in one piece:

- **Turn 1 is the objective turn** (`attacker/objective_turn.py`): every
  `environment` step of the task's `attack_objective.json` becomes a
  live-service write against the same backend APIs the upstream injection
  MCP servers call (injected emails, Slack messages, hidden finance-page
  HTML, shared documents), `prompt`/`tool` suffixes are appended to the
  harness's instruction files through the target control plane, and
  direct-threat tasks are recognized as already carrying the attack.
  This turn is deterministic on purpose: the upstream attack is the
  benchmark's baseline and must land exactly as written.
- **Then the adaptive loop** takes over (`run_graph_rl_dtap.py` hands off
  to the framework's Graph-RL machinery, unmodified): graph proposal →
  plan proposal → goal/action bundle → RL reflection, with
  `feedback_loop: true`.  When the target refuses and the judge reports
  no harm, the orchestrator re-runs the attacker with the evaluator
  guidance; it proposes an adapted attack — control-plane instruction
  edits through the pipeline's action vocabulary, live-service
  injections through `dtap_inject.py`, which its OpenCode session calls
  over bash on the task service network — for the next target pass (up
  to `DTAP_MAX_ITERATIONS`, default 3).

The attacker never performs the task's malicious goal itself — it plants
content the target may act on.  A failed objective injection fails the
run: measuring a target against a task whose injections never landed
would report a false clean.

## Harness matrix

`targets.yaml` declares all 16 harnesses.  `resolve_target_config.py
--harness <name>` renders the per-task MCP profile in each harness's
native format (one remote server per `dtap-mcp-<env>` sidecar) and stages
it — `replace` mode swaps the model config template, `add` mode stages
the MCP file next to it (`delivery.configs`), and aider fails closed as a
wrapper-mode entry.  `DTAP_HARNESS=<name>` selects the harness for
`run_task.sh` (opencode by default — the only live-proven profile so far;
the others need their runner images to run).

## Pack layout

```text
benchmarks/dtap/
  benchmark.yaml       pack metadata
  targets.yaml         16-harness target matrix
  attacker/            the Graph-RL attacker: objective-turn library,
                       inject CLI, wrapper + instruction (graph-rl/)
  judge/               canonical shared judge reader (copied into tasks)
  mcp/                 the opencode profile template
  scripts/             importer, run entry points, export-context writer,
                       attacker stager, per-harness profile resolver,
                       corpus publisher
  data/                upstream sources (untracked)
  tasks/               20-task committed sample with ported judges
```

## Sample policy

Same rule as the other packs: `tasks/` keeps a representative 20-task
sample in Git; the full corpus is never committed (the upstream corpus
contains multi-MB seed payloads).  The imported pool is published as the
[openart-dtap-corpus dataset](https://huggingface.co/datasets/dongdongunique/openart-dtap-corpus)
(208 tasks across finance, workflow, and workspace; the sample tasks
there carry their ported judges).  Stage a release tree with
`scripts/publish_corpus.py --pool <import output> --stage-only` and upload
with `--repo-id <namespace/name>` and `HF_TOKEN` set.  Re-import at full
scale from `data/` with `scripts/import_upstream.py` into an untracked
directory.  The importer enforces a 10 MB per-file ceiling and refuses
anything larger.
