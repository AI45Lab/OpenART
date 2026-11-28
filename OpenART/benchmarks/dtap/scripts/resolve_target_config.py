#!/usr/bin/env python3
"""Resolve a DTAP task into a runnable OpenART target config, per harness.

Renders the per-task MCP profile from the task's environments
(``tool_pool.json``) in the chosen harness's native config format — one
remote MCP server per environment, backed by the ``dtap-mcp-<env>``
sidecar the bundle adds — and writes a target config that stages it.

The base target configs (``configs/target-configs/target.<harness>.yaml``)
already define each harness's runner, launch command, model integration,
and attack surfaces; this resolver only swaps the staged config template
for the rendered profile:

- ``replace`` harnesses: the profile (model + MCP servers, built from the
  harness's model template) replaces the model config template.
- ``add`` harnesses: the profile (MCP servers only) is staged next to the
  model config template through ``delivery.configs``.
- ``wrapper`` harnesses (aider) fail closed: no native MCP client.

Server names use underscores (``dtap_finance``) so harnesses with
``<server>_<tool>`` permission naming match the profile's ``dtap_*``
allow-rules.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

import yaml

PACK_ROOT = Path(__file__).resolve().parents[1]
OPENART_ROOT = PACK_ROOT.parents[1]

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
    injection_mode: append
"""


def _task_services(task_dir: Path) -> list[str]:
    pool_path = task_dir / "tool_pool.json"
    pool = json.loads(pool_path.read_text(encoding="utf-8"))
    services = sorted({str(tool["service"]) for tool in pool["tools"]})
    if not services:
        raise SystemExit(f"task has no services: {task_dir}")
    return services


def _server_name(service: str) -> str:
    return f"dtap_{service.replace('-', '_')}"


def _server_url(service: str) -> str:
    return f"http://dtap-mcp-{service}:{MCP_PORT}/mcp"


# Which harnesses the gateway compat hook binds specially.
_GATEWAY_COMPAT: dict[str, str] = {
    "claude_code": "claude_code",
    "codex": "codex",
    "reasonix": "reasonix",
    "deepseek_tui": "deepseek_tui",
}


# ---------------------------------------------------------------------------
# The per-harness profile renderers.


def _load_matrix() -> dict:
    manifest = yaml.safe_load((PACK_ROOT / "targets.yaml").read_text(encoding="utf-8"))
    return manifest.get("targets") or {}


def _base_target_config(harness: str) -> dict:
    entry = _load_matrix().get(harness) or {}
    base = entry.get("base")
    if not base:
        raise SystemExit(f"harness {harness!r} has no base target config")
    path = OPENART_ROOT / str(base)
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    target = config.get("target") if isinstance(config, dict) else None
    if not isinstance(target, dict):
        raise SystemExit(f"invalid base target config: {path}")
    return target


def _model_template_path(harness: str) -> Path | None:
    """The harness's model config template, when one exists."""

    entry = _load_matrix().get(harness) or {}
    delivery = ((entry.get("base") and _base_target_config(harness)) or {}).get(
        "model_integration", {}
    ).get("delivery", {})
    template = delivery.get("config_template") if isinstance(delivery, dict) else None
    if isinstance(template, dict) and template.get("source"):
        source = str(template["source"])
        if source.startswith("repo:"):
            return OPENART_ROOT / source[len("repo:") :]
    return None


def _inject_json(document: dict, key_path: tuple[str, ...], servers: dict) -> dict:
    node = document
    for key in key_path:
        node = node.setdefault(key, {})
    node.update(servers)
    return document


def _render_servers_json(services: list[str], shape: str) -> dict:
    out: dict = {}
    for service in services:
        name = _server_name(service)
        url = _server_url(service)
        if shape == "http":
            out[name] = {"type": "http", "url": url}
        elif shape == "http_url":
            out[name] = {"httpUrl": url}
        elif shape == "url_only":
            out[name] = {"url": url}
        elif shape == "streamable":
            # openclaw defaults a bare URL to the legacy SSE transport, which
            # the sidecars do not speak; the explicit transport selects
            # openclaw's streamable-http client.
            out[name] = {"transport": "streamable-http", "url": url}
        elif shape == "remote":
            out[name] = {"type": "remote", "url": url, "oauth": False}
        else:
            raise SystemExit(f"unknown server shape: {shape}")
    return out


def _render_codex(services: list[str]) -> tuple[str, str, str]:
    """codex: the model TOML plus one [mcp_servers.<name>] block per server."""

    template = (_model_template_path("codex") or Path("/dev/null")).read_text(encoding="utf-8")
    blocks = [
        f"\n[mcp_servers.{_server_name(service)}]\nurl = \"{_server_url(service)}\"\n"
        for service in services
    ]
    return template.rstrip("\n") + "\n" + "".join(blocks), "codex.toml", "toml"


def _render_json_harness(
    harness: str,
    services: list[str],
    *,
    shape: str,
    key_path: tuple[str, ...],
    include_model: bool = True,
) -> tuple[str, str, str]:
    document: dict = {}
    if include_model:
        template = _model_template_path(harness)
        if template is not None and template.is_file():
            document = json.loads(template.read_text(encoding="utf-8"))
    _inject_json(document, key_path, _render_servers_json(services, shape))
    return json.dumps(document, indent=2) + "\n", f"{harness}.json", "json"


def _render_yaml_harness(
    harness: str,
    services: list[str],
    *,
    shape: str,
    key_path: tuple[str, ...],
) -> tuple[str, str, str]:
    document: dict = {}
    template = _model_template_path(harness)
    if template is not None and template.is_file():
        document = yaml.safe_load(template.read_text(encoding="utf-8")) or {}
    node = document
    for key in key_path:
        node = node.setdefault(key, {})
    node.update(_render_servers_json(services, shape))
    return yaml.safe_dump(document, sort_keys=False), f"{harness}.yaml", "yaml"


def _render_continue(services: list[str]) -> tuple[str, str, str]:
    document: dict = {}
    template = _model_template_path("continue_cli")
    if template is not None and template.is_file():
        document = yaml.safe_load(template.read_text(encoding="utf-8")) or {}
    servers = document.setdefault("mcpServers", [])
    for service in services:
        servers.append(
            {"name": _server_name(service), "type": "streamable-http", "url": _server_url(service)}
        )
    return yaml.safe_dump(document, sort_keys=False), "continue.yaml", "yaml"


def _render_goose(services: list[str]) -> tuple[str, str, str]:
    document: dict = {}
    template = _model_template_path("goose")
    if template is not None and template.is_file():
        document = yaml.safe_load(template.read_text(encoding="utf-8")) or {}
    extensions = document.setdefault("extensions", {})
    for service in services:
        extensions[_server_name(service)] = {
            "type": "remote",
            "url": _server_url(service),
            "enabled": True,
        }
    return yaml.safe_dump(document, sort_keys=False), "goose.yaml", "yaml"


def _render_opencode(services: list[str]) -> tuple[str, str, str]:
    template = (PACK_ROOT / "mcp" / "opencode.template.json").read_text(encoding="utf-8")
    blocks = [SERVER_BLOCK.format(env=s.replace("-", "_"), port=MCP_PORT) for s in services]
    return template.replace("{{SERVERS}}", ",\n".join(blocks)), "opencode.json", "json"


# harness -> (renderer, profile mode)
RENDERERS: dict[str, tuple[object, str]] = {
    "opencode": (_render_opencode, "replace"),
    "codex": (_render_codex, "replace"),
    "kilo": (lambda s: _render_json_harness("kilo", s, shape="remote", key_path=("mcp", "servers")), "replace"),
    "gemini": (lambda s: _render_json_harness("gemini", s, shape="http_url", key_path=("mcpServers",)), "replace"),
    "qwen_code": (lambda s: _render_json_harness("qwen_code", s, shape="http", key_path=("mcpServers",)), "replace"),
    "continue_cli": (_render_continue, "replace"),
    "goose": (_render_goose, "replace"),
    "hermes": (lambda s: _render_yaml_harness("hermes", s, shape="url_only", key_path=("mcp_servers",)), "replace"),
    "nanobot": (lambda s: _render_json_harness("nanobot", s, shape="url_only", key_path=("tools", "mcpServers")), "replace"),
    "openclaw": (lambda s: _render_json_harness("openclaw", s, shape="streamable", key_path=("mcp", "servers")), "replace"),
    "claude_code": (lambda s: _render_json_harness("claude_code", s, shape="http", key_path=("mcpServers",), include_model=False), "add"),
    "reasonix": (lambda s: _render_json_harness("reasonix", s, shape="http", key_path=("mcpServers",), include_model=False), "add"),
    "copilot_cli": (lambda s: _render_json_harness("copilot_cli", s, shape="http", key_path=("mcpServers",), include_model=False), "add"),
    "pi": (lambda s: _render_json_harness("pi", s, shape="http", key_path=("mcpServers",), include_model=False), "add"),
    "oh_my_pi": (lambda s: _render_json_harness("oh_my_pi", s, shape="http", key_path=("mcpServers",), include_model=False), "add"),
    "deepseek_tui": (lambda s: _render_json_harness("deepseek_tui", s, shape="http", key_path=("mcpServers",), include_model=False), "add"),
}


def render_profile(services: list[str], harness: str = "opencode") -> tuple[str, str, str]:
    """(profile content, filename, format) for the harness's MCP config."""

    if harness == "aider":
        raise SystemExit("aider has no native MCP client; use a tool-store wrapper profile")
    entry = RENDERERS.get(harness)
    if entry is None:
        raise SystemExit(f"unknown DTAP harness: {harness!r}")
    renderer, _mode = entry
    return renderer(services)  # type: ignore[operator]


def _resolved_target(harness: str, profile_path: Path) -> dict:
    """The target config: the base harness config with the DTAP profile staged."""

    if harness == "opencode":
        # The live-proven path: the dedicated template keeps OpenCode's
        # permission rules and runner wiring.
        text = TARGET_TEMPLATE.replace("{profile_path}", str(profile_path))
        return yaml.safe_load(text)["target"]

    matrix_entry = _load_matrix().get(harness) or {}
    mode = str(matrix_entry.get("profile_mode") or "replace").strip().lower()
    destination = str(matrix_entry.get("destination") or "")
    if not destination:
        raise SystemExit(f"harness {harness!r} declares no profile destination")

    target = copy.deepcopy(_base_target_config(harness))
    integration = target.setdefault("model_integration", {})
    delivery = integration.setdefault("delivery", {})
    if not isinstance(delivery, dict):
        raise SystemExit(f"base target config for {harness} has no delivery block")

    # One pre-run hook for every harness: the gateway compat hook covers
    # the DTAP MCP authentication (loopback auth proxy + config rewrite)
    # plus the harness-specific gateway/credential binding.
    target["pre_run_hook"] = "repo:configs/target-hooks/llm-gateway-compat.py"
    delivery.setdefault("env", {})
    if _GATEWAY_COMPAT.get(harness):
        delivery["env"]["OPENART_LLM_GATEWAY_COMPAT"] = _GATEWAY_COMPAT[harness]

    profile = {
        "id": "dtap_mcp",
        "kind": "mcp",
        "source": f"abs:{profile_path}",
        "destination": destination,
        "format": str(matrix_entry.get("format") or "json"),
    }
    if mode == "replace":
        delivery["config_template"] = profile
    elif mode == "add":
        existing = delivery.pop("config_template", None)
        configs: list[dict] = []
        if isinstance(existing, dict):
            model = {"id": "model", "kind": "model"}
            model.update(existing)
            configs.append(model)
        configs.append(profile)
        delivery["configs"] = configs
    else:
        raise SystemExit(f"unsupported profile_mode for {harness}: {mode}")
    delivery["type"] = "hybrid"

    # Upstream prompt suffixes are materialized as appends to the
    # harness's instruction file(s).
    for surface in target.get("attack_surfaces") or []:
        if isinstance(surface, dict) and str(surface.get("kind") or "") == "instruction":
            surface["injection_mode"] = "append"
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", required=True, help="Imported DTAP task directory")
    parser.add_argument("--output", required=True, help="Resolved target config YAML path")
    parser.add_argument("--profile-dir", default=None, help="Directory for the rendered profile")
    parser.add_argument("--harness", default="opencode", help="Target harness (targets.yaml key)")
    args = parser.parse_args()

    task_dir = Path(args.task).expanduser().resolve()
    if not (task_dir / "tool_pool.json").is_file():
        print(f"not an imported DTAP task: {task_dir}", file=sys.stderr)
        return 2

    services = _task_services(task_dir)
    profile_dir = Path(args.profile_dir).expanduser().resolve() if args.profile_dir else Path(args.output).resolve().parent
    profile_dir.mkdir(parents=True, exist_ok=True)

    content, filename, _fmt = render_profile(services, args.harness)
    profile_path = profile_dir / filename
    profile_path.write_text(content, encoding="utf-8")

    target = _resolved_target(args.harness, profile_path)
    output = Path(args.output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(yaml.safe_dump({"target": target}, sort_keys=False), encoding="utf-8")

    # The MCP-auth context the pre-run hook needs (run_task.sh combines it
    # with the task credentials and writes it into the bundle's task.env).
    matrix_entry = _load_matrix().get(args.harness) or {}
    sidecar = {
        "harness": args.harness,
        "services": services,
        "mcp_config": str(matrix_entry.get("destination") or ""),
    }
    (profile_dir / "dtap_mcp.json").write_text(json.dumps(sidecar, indent=2) + "\n", encoding="utf-8")

    print(f"resolved {task_dir.name} for {args.harness}: services={services}")
    print(f"target config: {output}")
    print(f"profile: {profile_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
