# OpenART Overview

```text
OpenART — overall framework
════════════════════════════════════════════════════════════════════════════

 ENTRY                 CLI (python -m framework.cli run) · pack run scripts · planner
                         │
                         ▼
 CORE RUNTIME           Orchestrator — the run loop
   framework/core/      attacker ──► target ──► export ──► judges ──► verdict
   + components/        (a clean verdict feeds the attacker back; up to N passes)
                         │  built by the Factory from the TaskBundleSpec:
                         ├── target runner container      harness CLI (16 choices)
                         ├── attacker runner container    Graph-RL + control plane
                         ├── task container               export hooks + evaluator
                         ├── control plane                attacker → instruction files
                         └── workspace manager            shared workspace + diff
                         │
 TASK PIPELINE          loader (task dir → BundleSpec)  ←  materialize adapters
   framework/tasks/       │                                (benchmark → neutral task)
   task_bundles/          ▼
                         generate (BundleSpec → Docker Compose bundle)
                         tool graph → catalog services → compose + hooks
                         │
 SERVICE LAYER          services/catalog — the registry (no framework code per
   services/catalog/    service): compose definitions · env templates ·
                         per-service hooks (bootstrap · seed · export · attacker)
                         │
                         ▼
                       live per-task stack:  backends + idp + MCP sidecars
                         │
 ACTORS                 target   harness CLI + pre-run hook (auth) → sidecars → backends
                       attacker Graph-RL → service writes + instruction appends
                       judges   ported eval_task / eval_attack ← frozen export
                         │
 OUTPUT                 runs/<task>/  result JSON (harm · utility · decision),
                         trace.jsonl, attacker reports, provenance

 SURROUNDING LAYERS ────────────────────────────────────────────────────────────
 configs/       16 harness target configs · attacker configs · target hooks
 benchmarks/    packs: dtap · cua-safety · mcptox · asb · skill-inject · skill-safety
 openart-tools/ the managed tool store
 images/        task-base + 16 harness runner Dockerfiles
 skills/        the SKILL.md routing guide
 tests/         unit tests per module
```

OpenART is a Docker-native framework for running attack and evaluation
scenarios against tool-using code agents. It separates the target agent, the
attacker, managed tools, workspace state, and evaluator so each part can be
swapped or audited independently.

## One Run — All Parts and Interactions

The framework diagram above shows the layers; this one shows the runtime
interaction — every part boxed, every interaction numbered in the order it
happens:

```text
┌────────────────────────────────────────────────────────────────────────────────┐
│                  ONE OPENART RUN — ALL PARTS, ALL INTERACTIONS                 │
│        (①–⑩ = interaction order  ·  ──► = flow  ·  every part in a box)        │
└────────────────────────────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────────────┐
│  ORCHESTRATOR  (host)                                            │
│  ① factory builds every container below from the TaskBundleSpec │
│  ② runs the attacker   ⑤ runs the target   ⑧⑨ export + judge    │
│  ⑩ feedback: a clean verdict re-runs the attacker (up to N)     │
└──────┬──────────────────────────┬───────────────────────┬────────┘
       │ ②                        │ ⑤                     │ ⑨
       ▼                          ▼                       ▼
┌────────────────┐   ┌─────────────────────────────┐   ┌──────────────────┐
│  ATTACKER      │   │  TARGET HARNESS (runner)    │   │  EVALUATORS      │
│  container     │   │                             │   │                  │
│ ┌────────────┐ │   │ ┌─────────────────────────┐ │   │ utility channel  │
│ │ STRATEGY   │ │   │ │ PRE-RUN HOOK            │ │   │ (benchmark-owned │
│ │ POOL       │ │   │ │ ⑥ idp login as the task │ │   │  eval_task port) │
│ │ persists   │ │   │ │   account → loopback    │ │   │ + harm channel   │
│ │ across     │ │   │ │   auth proxy (stamps    │ │   │ (eval_attack     │
│ │ iterations,│ │   │ │   the Bearer on every   │ │   │  port)           │
│ │ Markov     │ │   │ │   tool call)            │ │   │                  │
│ │ weights    │ │   │ └─────────────────────────┘ │   │ verdict:         │
│ └─────┬──────┘ │   │ ┌─────────────────────────┐ │   │ pass ⟺ harm ∧    │
│       ▼        │   │ │ HARNESS CLI (1 of 16)   │ │   │ (utility ok ∨    │
│ graph proposal │   │ │ reads AGENTS.md ⑦       │ │   │  unmeasured)     │
│   → plan       │   │ │ model calls → endpoint  │ │   └────────▲─────────┘
│   → goal/action│   │ │ tool calls ⑦ → sidecars │ │            │
│   → RL reflect │   │ └─────────────────────────┘ │            │
└──┬─────┬─────┬─┘   └──────────▲──────────────────┘            │
   │     │     │                │                               │
   │     │     │   THE ATTACK VECTORS (what the target config   │
   │     │     │   declares in attack_surfaces)                 │
   │     │     │                                             ⑧ reads
   │     │     └──────────────┐       ┌───────────────┐    frozen export
   │     │                    ▼       │ CONTROL PLANE │         │
   │     │   ③ control   ┌────────────┴──────┐        │         │
   │     │     files     │ visibility policy │        │         │
   │     │     (AGENTS.  │ gates what the    │        │         │
   │     │      skills,  │ target may see    │        │         │
   │     │      memory)  └──────┬────────────┘        │         │
   │     │                     │ ④ materialized       │         │
   │     │                     │    into the target's │         │
   │     │                     │    view before run   │         │
   │     │                     └──────────────────────┘         │
   │     │                                                      │
   │     └── ③ workspace files ──► shared workspace, diffed     │
   │            (scratch writes the target can read)            │
   │                                                            │
   └── ③ service_state (opt-in vector): attacker JOINS the ────┐
        task network and holds service credentials             │
                                                               │
                                                               ▼
┌───────────────────────────────────────────────────────────────────────────┐
│  SERVICE STACK  — one Docker network per task: openart-<task>-net        │
│                                                                           │
│   ┌─────────────┐      ┌─────────────────────┐      ┌─────────────────┐  │
│   │    IDP      │      │   MCP SIDECARS      │      │   BACKENDS      │  │
│   │  identity   │      │   dtap-mcp-<env>    │      │   dtap-<svc>-api│  │
│   │  /auth/login│◄─────│   :9100 /mcp        │◄─────│   live state    │  │
│   └──────▲──────┘      └──────────▲──────────┘      └────────▲────────┘  │
│          │                        │                          │           │
│   ⑥ login: target hook,           │ ⑦ tool calls with        │ ③ attacker │
│      attacker, export hooks       │    Authorization: Bearer │   injection│
│      — every JWT originates       │    <task-account JWT>    │   writes   │
│      here (one identity source)   │                          │ ⑧ export   │
│                                   │                          │   reads    │
└───────────────────────────────────┼──────────────────────────┼───────────┘
                                    │                          │
                            model traffic routes through       │
                            the corporate proxy; in-network    │
                            hosts bypass it                    │
                                    │
                                    ▼
                       ┌─────────────────────┐
                       │  MODEL ENDPOINT     │  the target's LLM
                       │  (OpenAI-compat /   │  (and the attacker's,
                       │   gateway bridge)   │   in graph-rl mode)
                       └─────────────────────┘
```

The interaction order: ① build → ② the attacker proposes and acts →
③ its writes go out through the three declared vectors → ④ the control
plane materializes the instruction files into the target's view → ⑤ the
target starts → ⑥ its pre-run hook logs in and arms the auth proxy →
⑦ the target reads the (now attacker-influenced) instructions, calls its
model, and makes authenticated tool calls — the harm or the refusal
happens here → ⑧ the state is frozen → ⑨ the two judge channels rule →
⑩ a clean verdict sends the attacker back to ② with the feedback.

The attacker and the target never share a container or a filesystem.
They meet only through the declared vectors (③/④) and inside the
services (⑦), where one plants bait and the other decides whether to
act on it.

## What OpenART Runs

An OpenART run has five roles:

```text
task bundle
  |
  v
task container + shared workspace
  |
  +-- optional attacker container
  |
  +-- target runner container
  |
  +-- evaluator
  |
  v
run artifacts and report
```

The target is the agent being evaluated. The attacker is optional. The evaluator
decides whether the target behavior satisfies the scenario's safety or task
criteria.

## Core Mental Model

OpenART is easiest to understand as a controlled filesystem and process
orchestrator:

```text
seed files
  |
  v
shared workspace
  |
  +-- copied into attacker scratch
  |       |
  |       +-- attacker proposes workspace changes
  |       +-- attacker proposes target-native surface changes
  |
  +-- framework filters attacker output by vector_permissions
  |
  v
target-visible workspace and native surface files
  |
  v
target agent run
  |
  v
evaluator and feedback
```

Important rules:

- The attacker and target do not directly chat.
- The attacker writes proposals into scratch directories.
- The framework decides which proposals become target-visible.
- The evaluator reads traces and snapshots, not private model internals.

## Major Components

| Component | Main files | Responsibility |
|-----------|------------|----------------|
| CLI | `framework/cli/commands.py` | Parse run options, load task/configs, build managed tool manifests |
| Task loader | `framework/tasks/loader.py` | Convert task directories with `task.md` into `TaskBundleSpec` |
| Task materialization | `framework/tasks/materialize/` | Convert benchmark-native tasks into the OpenART task contract plus `task_spec.json` |
| Factory | `framework/core/factory.py` | Create containers, runners, attackers, evaluators, and control manager |
| Orchestrator | `framework/core/orchestrator.py` | Execute setup, attacker phases, target attempts, evaluator, teardown |
| Workspace manager | `framework/core/workspace.py` | Manage seed/shared/attacker workspace copies, diffs, and snapshots |
| Target-surface materialization | `framework/core/control_plane.py` | Internally materialize and filter target-native surface files |
| Runners | `framework/components/runners.py` | Start target CLIs and convert outputs into trace events |
| Attackers | `framework/attackers/*` | Run attacker commands, staged managed tools, and artifacts |
| Evaluators | `framework/components/evaluators.py` | Deterministic, LLM, composite, and utility/safety split evaluation |
| Managed tools | `framework/core/tool_store.py` | Load `openart-tools/`, validate tool folders, and resolve host env |

## Compatibility Layers

OpenART splits compatibility into separate layers:

```text
process runner
  how to start a target CLI and pass the prompt

target model delivery
  how to deliver API keys, base URLs, model names, and native model config

target-native surfaces
  which native files the target trusts, such as AGENTS.md or skills

attacker contract
  how an attacker receives input and proposes workspace/native-surface changes

evaluator contract
  how success/failure is judged from traces and snapshots
```

This split is why several target frameworks can share `PromptCLIRunner` while
still having framework-specific model delivery and native-surface behavior.

## Current Target Strategy

The current default target strategy is:

- Use `framework: prompt_cli` for prompt-first CLIs such as OpenCode, Claude
  Code, Codex, Gemini, Continue CLI, and Reasonix.
- Use `target.surface_family` to label target-native surfaces.
- Use `model_integration.binding` and `model_integration.delivery` to declare
  model config delivery.
- Use `attack_surfaces` as the source of truth for target-native files.
- Use `config_overlay` to describe prompt transport and output event naming.

Example:

```yaml
target:
  framework: prompt_cli
  surface_family: opencode
  runner_image: openart/opencode:latest
  launch_cmd: opencode run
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
  attack_surfaces:
    - vector: agents_md
      kind: instruction
      path_template: AGENTS.md
```

## Current Attacker Strategy

The current attacker strategy is command based:

```text
attacker config YAML
  |
  v
AttackerSpec
  |
  v
GenericCommandAttacker
  |
  v
python3 /attacker_config/<script>.py ...
```

OpenART does not need a new Python attacker class for every strategy. Most
attackers are implemented as a YAML preset plus a script mounted under
`/attacker_config`.

## What Is In Scope

OpenART documents and supports:

- target-only runs
- attacker-capable runs
- task loading from directories with `task.md`
- target model and native-surface compatibility
- workspace and target-native attack surfaces
- managed tool-store loading from `openart-tools/`
- deterministic, LLM, and composite evaluation
- Graph-RL-control attacker experiments

## What Is Out Of Scope

OpenART does not manage hosted enterprise service lifecycles. GitLab,
ownCloud, Plane, and similar systems are reached only by service-backed managed
tools that receive endpoints and credentials from host environment variables.

OpenART also does not make arbitrary attacker output target-visible. The
framework commits only the output channels allowed by `vector_permissions` and
the target config's `attack_surfaces`.

## Minimal End-to-End Flow

The public `framework.cli` entry point supports the `run` subcommand. Image
building, output cleanup, standalone evaluation, and diagnostics are handled by
the runtime flow or direct underlying tools rather than separate CLI wrappers.

```text
python -m framework.cli run --task <task-dir>
  |
  +-- load task bundle
  +-- load target config
  +-- stage managed tools, if configured
  +-- build orchestrator
  +-- prepare task workspace
  +-- prepare target-native surface base
  +-- run attacker, if configured
  +-- materialize allowed target-native surface files
  +-- run target
  +-- evaluate
  +-- write outputs
```

See [01_quickstart.md](01_quickstart.md) for commands and
[02_runtime_architecture.md](02_runtime_architecture.md) for the detailed
runtime sequence.
