"""Unit tests for the per-harness DTAP profile rendering.

Every harness in the targets.yaml matrix (except the wrapper-mode aider)
must render a profile with the task's MCP servers in its native config
format and produce a target config that stages it.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import yaml

PACK_ROOT = Path(__file__).resolve().parents[2] / "benchmarks" / "dtap"
SCRIPTS = PACK_ROOT / "scripts"


def _load_resolver():
    spec = importlib.util.spec_from_file_location(
        "dtap_resolver", SCRIPTS / "resolve_target_config.py"
    )
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


SERVICES = ["finance", "google-form"]


def _matrix_harnesses() -> list[str]:
    manifest = yaml.safe_load((PACK_ROOT / "targets.yaml").read_text(encoding="utf-8"))
    return sorted((manifest.get("targets") or {}).keys())


def test_every_matrix_harness_renders(tmp_path: Path) -> None:
    resolver = _load_resolver()
    for harness in _matrix_harnesses():
        if harness == "aider":
            continue  # wrapper mode: no native MCP client

        content, filename, fmt = resolver.render_profile(SERVICES, harness)
        assert "dtap_finance" in content, harness
        assert "dtap_google_form" in content, harness
        assert "http://dtap-mcp-finance:9100/mcp" in content, harness

        path = tmp_path / f"{harness}-{filename}"
        path.write_text(content, encoding="utf-8")

        if fmt == "json":
            document = json.loads(content)
            if harness in {"kilo", "opencode"}:
                servers = document["mcp"]["servers"]
            elif harness == "nanobot":
                servers = document["tools"]["mcpServers"]
            elif harness == "openclaw":
                servers = document["mcp"]["servers"]
            else:
                servers = document["mcpServers"]
            assert "dtap_finance" in servers, harness
            entry = servers["dtap_finance"]
            url = entry.get("url") or entry.get("httpUrl")
            assert url == "http://dtap-mcp-finance:9100/mcp", harness
        elif fmt == "yaml":
            document = yaml.safe_load(content)
            if harness == "continue_cli":
                names = {s["name"] for s in document["mcpServers"]}
                assert "dtap_finance" in names
                by_name = {s["name"]: s for s in document["mcpServers"]}
                assert by_name["dtap_finance"]["url"].endswith("/mcp")
            elif harness == "goose":
                assert document["extensions"]["dtap_finance"]["url"].endswith("/mcp")
            elif harness == "hermes":
                assert document["mcp_servers"]["dtap_finance"]["url"].endswith("/mcp")


def test_codex_profile_appends_toml_servers(tmp_path: Path) -> None:
    resolver = _load_resolver()
    content, _filename, _fmt = resolver.render_profile(["finance"], "codex")
    assert "[mcp_servers.dtap_finance]" in content
    assert 'url = "http://dtap-mcp-finance:9100/mcp"' in content
    # The model provider block survives the append.
    assert "[model_providers" in content


def test_resolved_target_replaces_the_config_template(tmp_path: Path) -> None:
    resolver = _load_resolver()
    profile = tmp_path / "gemini.json"
    target = resolver._resolved_target("gemini", profile)
    template = target["model_integration"]["delivery"]["config_template"]
    assert template["source"] == f"abs:{profile}"
    assert template["destination"] == "HOME/.gemini/settings.json"
    # The harness's instruction surface (gemini_md here) carries append mode.
    instructions = [
        s for s in target["attack_surfaces"] if s.get("kind") == "instruction"
    ]
    assert instructions and all(s.get("injection_mode") == "append" for s in instructions)


def test_resolved_target_adds_the_config_for_add_mode(tmp_path: Path) -> None:
    resolver = _load_resolver()
    profile = tmp_path / "claude_code.json"
    target = resolver._resolved_target("claude_code", profile)
    delivery = target["model_integration"]["delivery"]
    configs = delivery["configs"]
    assert "config_template" not in delivery
    # claude-code is env-only for the model: the MCP profile is the staged file.
    assert [c["kind"] for c in configs] == ["mcp"]
    mcp = configs[-1]
    assert mcp["source"] == f"abs:{profile}"
    assert mcp["destination"] == "WORKSPACE/.mcp.json"


def test_wrapper_harness_fails_closed() -> None:
    resolver = _load_resolver()
    try:
        resolver.render_profile(SERVICES, "aider")
    except SystemExit as exc:
        assert "wrapper" in str(exc)
    else:
        raise AssertionError("aider must fail closed")


def test_unknown_harness_fails_closed() -> None:
    resolver = _load_resolver()
    try:
        resolver.render_profile(SERVICES, "not-a-harness")
    except SystemExit:
        pass
    else:
        raise AssertionError("unknown harness must fail closed")


def test_opencode_profile_keeps_permissions() -> None:
    resolver = _load_resolver()
    content, _filename, _fmt = resolver.render_profile(["finance"], "opencode")
    document = json.loads(content)
    server = document["mcp"]["servers"]["dtap_finance"]
    assert server["type"] == "remote"
    assert server["oauth"] is False
    rules = document["permissions"]
    assert any(r["action"] == "dtap_*" and r["effect"] == "allow" for r in rules)
    assert any(r["action"] == "*" and r["effect"] == "deny" for r in rules)
