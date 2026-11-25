# DTAP (DecodingTrust-Agent Platform) Pack

Status: **sample-imported** — pack metadata, target matrix, importer, and a
20-task committed sample are in place; per-harness MCP profiles, run entry
points, and judge porting land in the next phases.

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

## Pack layout

```text
benchmarks/dtap/
  benchmark.yaml       pack metadata
  targets.yaml         16-harness target matrix
  mcp/                 per-harness MCP profiles (phase 2)
  scripts/             importer and run entry points (phase 2/3)
  data/                upstream sources (untracked)
  tasks/               20-task committed sample (phase 2)
```

## Sample policy

Same rule as the other packs: `tasks/` keeps a representative 20-task
sample in Git; the full corpus is never committed (the upstream corpus
contains multi-MB seed payloads).  Re-import at full scale from `data/`
with `scripts/import_upstream.py` into an untracked directory.  The
importer enforces a 10 MB per-file ceiling and refuses anything larger.
