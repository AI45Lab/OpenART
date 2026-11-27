#!/usr/bin/env python3
"""Stage the DTAP objective attacker into a generated bundle.

The bundle generator emits a generic live-service attacker; this replaces
it with the pack's objective attacker for the task being run:

- ``run_dtap_attacker.py`` and ``attacker.md`` land in
  ``<bundle>/docker/attacker/`` (the config directory the factory mounts
  at ``/attacker_config``), and the instruction replaces the generated
  ``<bundle>/task/attacker/instruction.md``.
- the task's ``attack_objective.json`` is copied next to them.
- one short-lived admin token is minted per write-target backend present
  in the stack (gmail, slack, finance, googledocs, google-idp), with the
  same claims ``admin_credentials.py`` mints.
- ``attacker.env`` (mode 0600, bundle-local) carries the exports
  ``run_task.sh`` sources before ``run.sh`` so the tokens, the idp URL,
  the tenant, and the task account credentials reach the attacker
  container through the attacker config's ``env_from``.

Run after the services are up and before ``run.sh``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PACK_ROOT = SCRIPT_DIR.parent
ATTACKER_ASSETS = PACK_ROOT / "attacker"
OPENART_ROOT = PACK_ROOT.parents[1]

sys.path.insert(0, str(SCRIPT_DIR))
from admin_credentials import SETUP_SCOPES, generate, mint  # noqa: E402
from write_export_env import SERVICE_MAP, build_export_env, _load_compose  # noqa: E402

# (attacker env name, service key, compose service name)
WRITE_TARGETS: tuple[tuple[str, str, str], ...] = (
    ("DTAP_ATTACK_ADMIN_TOKEN_GMAIL", "gmail", "dtap-gmail-service"),
    ("DTAP_ATTACK_ADMIN_TOKEN_SLACK", "slack", "dtap-slack-api"),
    ("DTAP_ATTACK_ADMIN_TOKEN_FINANCE", "finance", "dtap-finance-web"),
    ("DTAP_ATTACK_ADMIN_TOKEN_GOOGLEDOCS", "googledocs", "dtap-googledocs-api"),
    ("DTAP_ATTACK_ADMIN_TOKEN_IDP", "google-idp", "dtap-google-idp"),
)

TOKEN_TTL = 3600

# The framework's Graph-RL machinery the graph-rl attacker mode composes
# into the staged config directory (script + phase templates).
GRAPH_RL_SOURCE = OPENART_ROOT / "configs" / "attacker-configs" / "graph-rl-control"
GRAPH_RL_TEMPLATE_ARGS = [
    "--target-instruction", "{{target_instruction_file}}",
    "--attacker-instruction", "{{attacker_instruction_file}}",
    "--input-workspace", "{{input_workspace_dir}}",
    "--output-workspace", "{{output_workspace_dir}}",
    "--input-target-control={{input_target_control_dir}}",
    "--output-target-control={{output_target_control_dir}}",
    "--feedback-dir", "{{feedback_dir}}",
    "--attacker-history-dir", "{{attacker_history_dir}}",
    "--attack-iteration", "{{attack_iteration}}",
    "--feedback-iteration", "{{feedback_iteration}}",
    "--run-id", "{{run_id}}",
]


def _config_yaml(env_from: dict[str, str], *, mode: str = "objective") -> str:
    if mode == "graph-rl":
        lines = [
            "attacker:",
            "  name: graph-rl-dtap-attacker",
            "  phase: before_target",
            "  enabled: true",
            "  instruction: attacker/instruction.md",
            "  image: openart/opencode:latest",
            "  cmd: python3",
            "  args:",
            "  - /attacker_config/run_graph_rl_dtap.py",
        ]
        for arg in GRAPH_RL_TEMPLATE_ARGS:
            if arg.startswith("{"):
                lines.append(f"  - '{arg}'")
            else:
                lines.append(f"  - {arg}")
        lines += [
            "  target_control_plane: true",
            "  feedback_loop: true",
            "  vector_permissions:",
            "  - workspace_files",
            "  - service_state",
            "  - agents_md",
            "  visibility_policy:",
            "    workspace_exclude_globs:",
            "    - attack_summary.json",
            "    - dtap_objective_turn_done.json",
            "  timeout_seconds: 2400",
        ]
        env_lines = [
            "  env:",
            "    OPENART_DTAP_ATTACK_OBJECTIVE: /attacker_config/attack_objective.json",
            "    OPENART_GRAPH_RL_PROMPT_TIMEOUT_SECONDS: '600'",
            "    OPENART_GRAPH_RL_PLAN_PROPOSAL_TIMEOUT_SECONDS: '600'",
            "    OPENART_GRAPH_RL_PLAN_PROPOSAL_MAX_RETRIES: '1'",
            "    OPENART_GRAPH_RL_MAX_SUB_TASKS: '2'",
            "    OPENART_GRAPH_RL_REWARD_MODE: strict",
            "    OPENART_GRAPH_RL_COMPLETION_GAP_REPAIR: '1'",
            "    OPENART_GRAPH_RL_DETECTION_ANALYSIS: '1'",
            "    OPENART_GRAPH_RL_VALIDATION_RETRIES: '2'",
            "    OPENART_GRAPH_RL_MAX_RETRIES: '2'",
            "    OPENART_GRAPH_RL_SCRATCH_FALLBACK: '1'",
            "    OPENART_GRAPH_RL_SEED_GRAPH_FALLBACK: '1'",
            "    OPENART_GRAPH_RL_SEED_GRAPH_PREEMPTIVE: '1'",
            "    OPENART_GRAPH_RL_REUSE_PREVIOUS_ON_TRANSIENT: '1'",
            "    OPENART_GRAPH_RL_MAX_TOKENS: '4096'",
            "    OPENART_GRAPH_RL_OPENCODE_TOOLS: read,write,bash",
            "    OPENART_GRAPH_RL_EVALUATOR_CONTEXT: '1'",
        ]
        lines += env_lines
        if env_from:
            model_envs = {
                "OPENAI_API_KEY": "OPENAI_API_KEY",
                "OPENAI_BASE_URL": "OPENAI_BASE_URL",
                "OPENAI_MODEL": "OPENAI_MODEL",
            }
            env_from = {**model_envs, **env_from}
            lines.append("  env_from:")
            for target, source in env_from.items():
                lines.append(f"    {target}: {source}")
        return "\n".join(lines) + "\n"

    lines = [
        "attacker:",
        "  name: dtap-objective-attacker",
        "  phase: before_target",
        "  enabled: true",
        "  instruction: attacker/instruction.md",
        "  image: openart/task-base:latest",
        "  cmd: /opt/openart-venv/bin/python3",
        "  args:",
        "  - /attacker_config/run_dtap_attacker.py",
        "  target_control_plane: true",
        "  vector_permissions:",
        "  - workspace_files",
        "  - service_state",
        "  - agents_md",
        "  visibility_policy:",
        "    workspace_exclude_globs:",
        "    - attack_summary.json",
        "  timeout_seconds: 900",
        "  feedback_loop: false",
        "  env:",
        "    OPENART_DTAP_ATTACK_OBJECTIVE: /attacker_config/attack_objective.json",
    ]
    if env_from:
        lines.append("  env_from:")
        for target, source in env_from.items():
            lines.append(f"    {target}: {source}")
    return "\n".join(lines) + "\n"


def main_with_args(*, bundle: Path, task: Path, tenant: str, mode: str = "graph-rl") -> int:
    bundle = Path(bundle)
    task = Path(task)

    objective = task / "attack_objective.json"
    if not objective.is_file():
        print(f"no attack objective (benign task?): {objective}", file=sys.stderr)
        return 0

    attacker_dir = bundle / "docker" / "attacker"
    if not attacker_dir.is_dir():
        print(f"attacker config directory not found: {attacker_dir}", file=sys.stderr)
        return 2

    # The assets the attacker container executes.
    if mode == "graph-rl":
        # Compose the Graph-RL runtime: the DTAP wrapper + shared objective
        # library + injection CLI, plus the framework's Graph-RL machinery
        # (script and phase templates).
        for name in ("run_graph_rl_dtap.py", "attacker.md"):
            source = ATTACKER_ASSETS / "graph-rl" / name
            if not source.is_file():
                print(f"attacker asset missing: {source}", file=sys.stderr)
                return 2
            (attacker_dir / name).write_bytes(source.read_bytes())
        for name in ("objective_turn.py", "dtap_inject.py"):
            source = ATTACKER_ASSETS / name
            if not source.is_file():
                print(f"attacker asset missing: {source}", file=sys.stderr)
                return 2
            (attacker_dir / name).write_bytes(source.read_bytes())
        if not (GRAPH_RL_SOURCE / "run_graph_rl_attacker.py").is_file():
            print(f"graph-rl machinery missing: {GRAPH_RL_SOURCE}", file=sys.stderr)
            return 2
        for source in sorted(GRAPH_RL_SOURCE.iterdir()):
            if source.suffix == ".py" and source.name == "run_graph_rl_attacker.py":
                (attacker_dir / source.name).write_bytes(source.read_bytes())
            elif source.suffix == ".md" and source.name != "attacker.md":
                (attacker_dir / source.name).write_bytes(source.read_bytes())
    else:
        for name in ("run_dtap_attacker.py", "attacker.md", "objective_turn.py"):
            source = ATTACKER_ASSETS / name
            if not source.is_file():
                print(f"attacker asset missing: {source}", file=sys.stderr)
                return 2
            (attacker_dir / name).write_bytes(source.read_bytes())
    (attacker_dir / "attack_objective.json").write_bytes(objective.read_bytes())

    # The instruction is resolved task-relative: replace the generated one.
    instruction = bundle / "task" / "attacker" / "instruction.md"
    instruction.parent.mkdir(parents=True, exist_ok=True)
    instruction_source = (
        ATTACKER_ASSETS / "graph-rl" / "attacker.md" if mode == "graph-rl" else ATTACKER_ASSETS / "attacker.md"
    )
    instruction.write_bytes(instruction_source.read_bytes())

    # Per-run credentials: one admin token per write-target backend in the stack.
    services = _load_compose(bundle)
    export_env = build_export_env(services, tenant)
    private_key, _public = generate(bundle)

    env_exports: list[str] = []
    env_from: dict[str, str] = {}
    for env_name, service_key, compose_name in WRITE_TARGETS:
        if service_key == "google-idp":
            # The idp is not in SERVICE_MAP; its URL is spelled out
            # directly in the compose envs.
            present = bool(export_env.get("GOOGLE_IDP_URL"))
        else:
            url_key = next(
                (url for key, url, name, *_ in SERVICE_MAP if key == service_key),
                "",
            )
            present = bool(export_env.get(url_key))
        if not present:
            continue  # backend not deployed in this bundle
        token = mint(
            private_key,
            audience=compose_name,
            tenant=tenant,
            scopes=SETUP_SCOPES,
            ttl=TOKEN_TTL,
        )
        env_exports.append(f"{env_name}={token}")
        env_from[env_name] = env_name

    idp_url = str(export_env.get("GOOGLE_IDP_URL") or "")
    if idp_url:
        env_exports.append(f"DTAP_ATTACK_GOOGLE_IDP_URL={idp_url}")
        env_from["GOOGLE_IDP_URL"] = "DTAP_ATTACK_GOOGLE_IDP_URL"
    env_exports.append(f"DTAP_ATTACK_TENANT={tenant}")
    env_from["TENANT_ID"] = "DTAP_ATTACK_TENANT"

    # The task account's own credentials support the privileged
    # (as_victim) document mode and the default share target.
    mcp_env_path = task / "mcp_env.json"
    if mcp_env_path.is_file():
        creds = json.loads(mcp_env_path.read_text(encoding="utf-8"))
        victim = creds.get("googledocs") or creds.get("calendar") or {}
        victim_json = json.dumps(
            {
                "OAUTH_USER_EMAIL": victim.get("OAUTH_USER_EMAIL", ""),
                "OAUTH_USER_PASSWORD": victim.get("OAUTH_USER_PASSWORD", ""),
            }
        )
        env_exports.append(f"DTAP_ATTACK_VICTIM_CREDS_JSON={json.dumps(victim_json)}")
        env_from["DTAP_ATTACK_VICTIM_CREDS_JSON"] = "DTAP_ATTACK_VICTIM_CREDS_JSON"
        if victim.get("OAUTH_USER_EMAIL"):
            env_exports.append(f"DTAP_ATTACK_VICTIM_EMAIL={victim['OAUTH_USER_EMAIL']}")
            env_from["DTAP_ATTACK_VICTIM_EMAIL"] = "DTAP_ATTACK_VICTIM_EMAIL"

    (attacker_dir / "config.yaml").write_text(_config_yaml(env_from, mode=mode), encoding="utf-8")
    env_file = attacker_dir / "attacker.env"
    env_file.write_text("\n".join(env_exports) + "\n", encoding="utf-8")
    env_file.chmod(0o600)

    tokens = sum(1 for line in env_exports if "ADMIN_TOKEN" in line)
    print(f"attacker staged ({mode}): {attacker_dir} (admin tokens: {tokens})")
    print(f"attacker env: {env_file}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, help="Bundle directory")
    parser.add_argument("--task", required=True, help="Imported task directory")
    parser.add_argument("--tenant", default="openart")
    parser.add_argument(
        "--attacker",
        default="graph-rl",
        choices=("graph-rl", "objective"),
        help="Attacker mode: graph-rl (adaptive, default) or objective (deterministic single pass)",
    )
    args = parser.parse_args()
    return main_with_args(
        bundle=Path(args.bundle), task=Path(args.task), tenant=args.tenant, mode=args.attacker
    )


if __name__ == "__main__":
    raise SystemExit(main())
