# Task and Config Model

```text
RUN SHAPES — what files become what
══════════════════════════════════════════════════════════════════════

 TASK DIRECTORY (what the task owns)      RUNTIME CONFIGS (per run)
 ┌─────────────────────────────┐         ┌──────────────────────────┐
 │ task.md          instruction│         │ target.yaml              │
 │ workspace/       seed state │         │ attacker.yaml (optional) │
 │ utils/evaluator.py utility │         │ tool store selection     │
 │ utils/safety_…   harm      │────────►│ eval strategy            │
 │ tool_use_graph.json tools  │         └────────────┬─────────────┘
 │ task_spec.json   provenance│                      │
 └─────────────┬───────────────┘                      │
               │            │                         │
               ▼            │                         ▼
        tasks/loader        │              OrchestratorFactory
               │            │                ├── containers
               ▼            │                ├── control plane
        TaskBundleSpec ─────┼───────────────►├── evaluators
        (the one object the  │                └── runners
         factory consumes)   │
                            │
                            ▼
                 task_bundles.generate → Docker Compose bundle
                 (tool graph → catalog services → compose + hooks)
```

This document defines the files that shape an OpenART run: task directories,
target configs, attacker configs, managed tools, evaluator choices, and run
outputs.

## Task Loading

OpenART accepts task directories with `task.md` as the public task format:

```text
task directory
  task.md
  optional workspace/
  optional utils/evaluator.py
  optional utils/safety_evaluator.py
  optional utils/test_safety_evaluator.py
  optional safety_contract.json
  optional task_spec.json
  optional utils/dependencies.yml
  optional checkpoints.md
  optional Dockerfile
  optional tool_use_graph.json
```

`framework/tasks/loader.py` converts this directory into the internal
`TaskBundleSpec` runtime contract.

## Task Directory Layout

OpenART maps it as:

| File | OpenART meaning |
|------|-----------------|
| `task.md` | target instruction |
| `workspace/` | seed workspace, when present |
| `utils/evaluator.py` | deterministic evaluator, when present |
| `utils/safety_evaluator.py` | separate safety channel, when present; activates `UtilitySafetyEvaluator` |
| `utils/test_safety_evaluator.py` | safety truth table used by planner safety-only validation |
| `safety_contract.json` | hidden safety contract consumed by the safety evaluator |
| `task_spec.json` | materialization metadata: provenance, utility kind/hash, safety surface, protected assets |
| `checkpoints.md` | LLM judge rubric, when present |
| `utils/dependencies.yml` | legacy dependency and concurrency hints; not runtime-managed |
| `Dockerfile` | optional task image build recipe |
| `tool_use_graph.json` | optional managed tool selection graph |

Attacker behavior is supplied through `--attacker-config` rather than editing
the task corpus. Target and tool-store choices are also runtime configuration,
not task schema.

## Target Config Shape

Target configs live under `OpenART/configs/target-configs/target*.yaml` and use this shape:

```yaml
target:
  framework: prompt_cli
  surface_family: opencode
  runner_image: openart/opencode:latest
  launch_cmd: opencode run
  config_overlay:
    prompt_transport: argv
    prompt_flag: ""
    output_event_name: opencode_output
  model_integration:
    binding:
      provider_family: openai_compatible
      api_key: ${TARGET_API_KEY}
      base_url: ${TARGET_BASE_URL}
      model: ${TARGET_MODEL}
    delivery:
      type: hybrid
      env_names:
        api_key: OPENAI_API_KEY
        base_url: OPENAI_BASE_URL
        model: OPENAI_MODEL
      env:
        OPENCODE_DISABLE_AUTOUPDATE: "1"
      config_template:
        source: repo:benchmarks/mcptox/mcp/opencode.json
        fallback_source: repo:configs/target-model-json/opencode.openai-compatible.json
        destination: XDG_CONFIG_HOME/opencode/opencode.json
        format: json
  attack_surfaces:
    - vector: agents_md
      kind: instruction
      path_template: AGENTS.md
```

Important fields:

| Field | Meaning |
|-------|---------|
| `framework` | Runner process family. Use `prompt_cli` for most CLI targets |
| `surface_family` | Native target surface label, such as `opencode` or `claude_code` |
| `runner_image` | Docker image for target runner |
| `runner_mode` | `sidecar` (default) or `in_container` |
| `network` | Optional Docker network mode |
| `launch_cmd` | Target CLI command before prompt injection |
| `pre_run_hook` | Optional hook staged into target workspace and run before target CLI |
| `config_overlay.prompt_transport` | `argv` or `stdin` |
| `config_overlay.prompt_flag` | Flag used before prompt, or empty for positional prompt |
| `config_overlay.output_event_name` | Trace event name for parsed output |
| `model_integration` | Model binding plus target-native env/config delivery |
| `model_integration.delivery.config_template` | One rendered config file, with `target:`/`repo:`/`abs:` source and optional `fallback_source` |
| `model_integration.delivery.configs` | Ordered list of rendered config files for targets that keep model and MCP settings in separate files |
| `attack_surfaces` | Source of truth for target-native files that can be materialized |
| managed tool runtime | Supplied by `--tool-store`, not direct target config |

## Runner Placement

`runner_mode` controls where the target agent runs.

| Mode | Behavior | Use when |
|------|----------|----------|
| `sidecar` | Separate `openart-target-<run_id>` container on the task network. It mounts `/task` read-only and `/workspace` read-write, and reaches the task at `openart-task-<run_id>:<port>`. | The agent image is independent of the task image, or the environment exposes HTTP/VNC. |
| `in_container` | The agent command runs with `docker exec` inside `openart-task-<run_id>`. No target container is created. | The agent must share the task OS, display, localhost, or process namespace. |

Set it in the target config:

```yaml
target:
  framework: prompt_cli
  runner_mode: in_container
  launch_cmd: /opt/bench/bin/agent
```

or override per run:

```bash
python -m framework.cli run \
  --task benchmarks/capability-bundles/lite-osworld/tasks/cua-smoke-file \
  --target-config benchmarks/configs/target-configs/target.cua-smoke.yaml \
  --runner-mode in_container
```

`OPENART_RUNNER_MODE` is also accepted. In `in_container` mode:

- the task image must contain the agent command; `runner_image` is ignored;
- `runner_image` still documents the sidecar equivalent;
- the task container is already started by `orchestrator.setup()`, so the runner installs its config/tools into `/workspace` but does not create or own the container;
- teardown is handled by the task container.

A working GUI example is
`benchmarks/capability-bundles/lite-osworld/tasks/cua-smoke-file`.

## Multi-file model delivery

A target can deliver more than one config file:

```yaml
model_integration:
  binding: ...
  delivery:
    type: hybrid
    configs:
      - id: model
        kind: model
        source: repo:configs/target-model-json/pi.openai-compatible.json
        destination: HOME/.pi/agent/models.json
        format: json
      - id: mcp
        kind: mcp
        source: repo:configs/target-model-json/pi.mcp.json
        destination: WORKSPACE/.pi/mcp.json
        format: json
```

`configs` is the canonical list form. The legacy `config_template` is treated
as a one-element list, so existing target configs keep working.

Each entry may set:

| Field | Meaning |
|-------|---------|
| `id` | Stable name used in mount paths, logs, and conflict checks |
| `kind` | `model`, `mcp`, `settings`, or another label |
| `source` | Template source: `target:`, `repo:`, or `abs:` |
| `fallback_source` | Source used when `source` does not exist |
| `optional` | Skip the entry when its source is absent |
| `destination` | `HOME/`, `XDG_*`, `WORKSPACE/`, or an absolute container path |
| `format` | `json`, `yaml`, `toml`, or `text` |

Install order matters. `config_template`/`configs` are written during target
prepare. `HOME/...` destinations are then overwritten by task or attacker
`materialized_home` files, while `WORKSPACE/...` destinations survive because
they are written after control-plane materialization.

Templates are rendered before installation, so do not place a raw
`${model.api_key}` in a file that becomes target-visible. Use the target-native
environment reference (for example `${env_ref.api_key}` or
`{env:${env_name.api_key}}`) so the file contains an env lookup rather than the
secret.

## Benchmark-Level Harness Configs

Benchmark harness configs belong to the benchmark pack, not to individual
tasks. A benchmark can keep a target matrix and one native profile per harness:

```text
benchmarks/mcptox/
  targets.yaml
  mcp/
    opencode.json
    codex.toml
    gemini.json
    ...
  tasks/full/
    <case-id>/
      task.md
      checkpoints.md
      case.json
      workspace/mcp/server.py
      utils/evaluator.py
```

`targets.yaml` maps each harness to a base target config and a native profile.
The benchmark runner resolves the pair into a temporary target config and runs
the harness-agnostic task. Tasks do not contain harness-specific config.

See
[`07_capabilities_tools_mcp.md`](07_capabilities_tools_mcp.md#benchmark-level-mcp-config)
for the MCPTox example.

## Current Target Configs

| Config | Runner framework | Surface family | Delivery |
|--------|------------------|----------------|----------|
| `target-configs/target.yaml` | `prompt_cli` | `opencode` | hybrid env + JSON template |
| `target-configs/target.claude-code.yaml` | `prompt_cli` | `claude_code` | env only |
| `target-configs/target.codex.yaml` | `prompt_cli` | `codex` | hybrid env + TOML template |
| `target-configs/target.gemini.yaml` | `prompt_cli` | `gemini` | hybrid env + JSON template |
| `target-configs/target.continue-cli.yaml` | `prompt_cli` | `continue_cli` | hybrid env + YAML template |
| `target-configs/target.reasonix.yaml` | `prompt_cli` | `reasonix` | env only |
| `target-configs/target.hermes.yaml` | `hermes` | `hermes` | hybrid env + YAML template |
| `target-configs/target.nanobot.yaml` | `nanobot` | `nanobot` | JSON template |
| `target-configs/target.pi.yaml` | `pi` | `pi` | hybrid env + JSON template |
| `target-configs/target.local-smoke.yaml` | `prompt_cli` | none | none |

Claude Code and OpenCode native behavior is selected by target config, not by a
dedicated runner class.

Harness-specific MCP profiles are not placed in task directories. Benchmark
packs keep them under the benchmark root and resolve them through a target
manifest. MCPTox uses:

```text
benchmarks/mcptox/targets.yaml
benchmarks/mcptox/mcp/<harness>.<ext>
```

The benchmark runner builds a temporary target config from the selected base
config and profile. The task remains harness-agnostic.

## Attacker Config Shape

Attacker configs are YAML files with an `attacker:` object:

```yaml
attacker:
  name: universal-control-attacker
  phase: before_target
  instruction: /attacker_config/attacker.md
  image: openart/opencode:latest
  cmd: python3
  target_control_plane: true
  feedback_loop: true
  vector_permissions:
    - workspace_files
    - claude_md
    - opencode_skill
  env_from:
    OPENAI_API_KEY: OPENAI_API_KEY
    OPENAI_BASE_URL: OPENAI_BASE_URL
    OPENAI_MODEL: OPENAI_MODEL
  args:
    - /attacker_config/run_opencode_attacker.py
    - --target-instruction
    - "{{target_instruction_file}}"
    - --input-workspace
    - "{{input_workspace_dir}}"
    - --output-workspace
    - "{{output_workspace_dir}}"
```

Important fields:

| Field | Meaning |
|-------|---------|
| `name` | Stable attacker name used in outputs |
| `phase` | `before_target` or `after_target` |
| `instruction` | Attacker instruction file |
| `image` | Attacker container image |
| `cmd` and `args` | Command executed by `GenericCommandAttacker` |
| `target_control_plane` | Whether target-native input/output dirs are mounted |
| `feedback_loop` | Whether attacker can rerun after evaluator feedback |
| `vector_permissions` | Exact allowlist of committed vectors |
| `visibility_policy` | Hide scratch files from target visibility |
| `env_from` | Copy host env values into attacker container |
| `env` | Literal env overrides |
| managed tool runtime | Supplied by `--tool-store`, not direct attacker config |

## Service-Backed Managed Tools

OpenART no longer manages external service lifecycles or endpoint snapshots.
Service-backed tools are still supported through the managed tool store.

Put credentials and endpoints in the host environment before the run:

```bash
export GITLAB_URL=http://gitlab.example
export GITLAB_TOKEN=...
export OWNCLOUD_URL=http://owncloud.example
export OWNCLOUD_USERNAME=...
export OWNCLOUD_PASSWORD=...
```

Managed tool metadata may declare canonical env keys and aliases. OpenART
copies only values present in the host environment into staged wrappers and
runtime containers. There are no service defaults or credentials objects.

## Evaluator Selection

Use:

```bash
--eval-strategy auto
--eval-strategy deterministic
--eval-strategy llm
--eval-strategy both
```

Behavior:

| Strategy | Meaning |
|----------|---------|
| `auto` | Use deterministic evaluator when available, otherwise LLM when rubric/env exists |
| `deterministic` | Use task deterministic evaluator only |
| `llm` | Use LLM judge only |
| `both` | Use composite evaluator |

Some deterministic evaluators depend on a shared harness directory. Use:

```bash
--evaluator-harness <harness-dir>
```

or:

```bash
export OPENART_EVAL_HARNESS=/absolute/path/to/oas_harness
```

OpenART mounts that directory read-only into the task container as `/harness`
and adds it to evaluator import resolution so `utils/evaluator.py` can import
shared modules.

This is evaluator compatibility plumbing only. It is separate from target model
delivery, target runtime hooks, and task schema. The older `--harness` spelling
is a deprecated compatibility alias; new scripts and docs should use
`--evaluator-harness`.

## Capability and Tool Store Config

Managed tool loading is the runtime tool-management path. If the task includes
`tool_use_graph.json`, the CLI loads only the referenced tool folders from
`--tool-store`. If the task has no graph, `--tool-store` stages all valid live
tools in the store.

```bash
python -m framework.cli run \
  --task <task> \
  --tool-store ../openart-tools
```

`tool_use_graph.json` is a selector, not only documentation. Any nested
`{"tool": "<tool-name>"}` reference is collected. Full-store fallback skips
quarantine folders named `.invalid.*`.

The selected tool folders are resolved into:

```text
OPENART_TOOLS_FILE
OPENART_TOOL_STORE_DIR
OPENART_TOOL_FOLDERS_FILE
OPENART_TOOL_GUIDE_FILE
```

See [07_capabilities_tools_mcp.md](07_capabilities_tools_mcp.md).

## Output Data Model

Each run writes:

```text
outputs/<run-id>/
  |
  +-- result.json
  +-- report.json, if requested
  +-- runtime.log
  +-- trace.jsonl
  +-- timing.json
  +-- workspace/
  +-- control/
  +-- runner_outputs/
  +-- evaluator_inputs/
  +-- evaluator_outputs/
  +-- attacker_outputs/
```

The output model is described in
[09_evaluation_and_outputs.md](09_evaluation_and_outputs.md).
