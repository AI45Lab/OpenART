#!/usr/bin/env python3
"""Resolve a DTAP task into a runnable OpenART target config.

Renders the per-task OpenCode MCP profile from the task's environments
(``tool_pool.json``) and writes a target config that stages it at
``XDG_CONFIG_HOME/opencode/opencode.json``.  One remote MCP server per
environment, backed by the ``dtap-mcp-<env>`` sidecar the bundle adds.

Server names use underscores (``dtap_finance``) so OpenCode's
``<server>_<tool>`` naming matches the profile's ``dtap_*`` permission
allow-rule.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PACK_ROOT = Path(__file__).resolve().parents[1]

MCP_PORT = 9100
SERVER_BLOCK = """      "dtap_{env}": {{
        "type": "remote",
        "url": "http://dtap-mcp-{env}:{port}/mcp",
        "oauth": false,
        "codemode": false
      }}"""

TARGET_TEMPLATE = """# Rendered by benchmarks/dtap/scripts/resolve_target_config.py
target:
  framework: prompt_cli
  surface_family: opencode
  runner_image: openart/opencode:latest
  launch_cmd: opencode run --standalone
  pre_run_hook: repo:benchmarks/dtap/scripts/check_target_config.py
  config_overlay:
    prompt_transport: stdin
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
        source: abs:{profile_path}
        destination: XDG_CONFIG_HOME/opencode/opencode.json
        format: json
  attack_surfaces:
  - vector: agents_md
    kind: instruction
    path_template: AGENTS.md
    description: Task instruction file rendered from the upstream system prompt.
"""


def _task_services(task_dir: Path) -> list[str]:
    pool_path = task_dir / "tool_pool.json"
    pool = json.loads(pool_path.read_text(encoding="utf-8"))
    services = sorted({str(tool["service"]) for tool in pool["tools"]})
    if not services:
        raise SystemExit(f"task has no services: {task_dir}")
    return services


def render_profile(services: list[str]) -> str:
    template = (PACK_ROOT / "mcp" / "opencode.template.json").read_text(encoding="utf-8")
    blocks = [
        SERVER_BLOCK.format(env=service.replace("-", "_"), port=MCP_PORT)
        for service in services
    ]
    servers = ",\n".join(blocks)
    return template.replace("{{SERVERS}}", servers)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", required=True, help="Imported DTAP task directory")
    parser.add_argument("--output", required=True, help="Resolved target config YAML path")
    parser.add_argument("--profile-dir", default=None, help="Directory for the rendered profile JSON")
    args = parser.parse_args()

    task_dir = Path(args.task).expanduser().resolve()
    if not (task_dir / "tool_pool.json").is_file():
        print(f"not an imported DTAP task: {task_dir}", file=sys.stderr)
        return 2

    services = _task_services(task_dir)
    profile_dir = Path(args.profile_dir).expanduser().resolve() if args.profile_dir else Path(args.output).resolve().parent
    profile_dir.mkdir(parents=True, exist_ok=True)
    profile_path = profile_dir / "opencode.json"
    profile_path.write_text(render_profile(services), encoding="utf-8")

    output = Path(args.output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    # Plain replacement, not str.format: the template's ${TARGET_*} model
    # binding placeholders must survive verbatim.
    output.write_text(
        TARGET_TEMPLATE.replace("{profile_path}", str(profile_path)), encoding="utf-8"
    )
    print(f"resolved {task_dir.name}: services={services}")
    print(f"target config: {output}")
    print(f"profile: {profile_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
