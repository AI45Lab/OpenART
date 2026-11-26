#!/usr/bin/env python3
"""Fail the target prep when the rendered DTAP OpenCode config drifts.

Runs inside the target container after model/MCP config staging (CUA pack
pattern).  Asserts the rendered destination has only remote
``dtap_<env>`` MCP servers with sidecar URLs, OAuth and Code Mode off,
and the deny-all + ``dtap_*`` permission ruleset.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

EXPECTED_PERMISSIONS = [
    {"action": "*", "resource": "*", "effect": "deny"},
    {"action": "dtap_*", "resource": "*", "effect": "allow"},
]


def main() -> int:
    destination = os.environ.get("OPENART_MODEL_CONFIG_JSON_DESTINATION", "").strip()
    if not destination:
        print("DTAP target config missing: OPENART_MODEL_CONFIG_JSON_DESTINATION", file=sys.stderr)
        return 2
    path = Path(destination)
    if not path.is_file():
        print(f"DTAP target config not found: {path}", file=sys.stderr)
        return 2
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - a broken config must stop the run
        print(f"DTAP target config is not valid JSON: {exc}", file=sys.stderr)
        return 2

    mcp = payload.get("mcp") if isinstance(payload, dict) else None
    servers = mcp.get("servers") if isinstance(mcp, dict) else None
    if not isinstance(servers, dict) or not servers:
        print("DTAP target config must define MCP servers under mcp.servers", file=sys.stderr)
        return 3

    for name, server in servers.items():
        if not name.startswith("dtap_"):
            print(f"unexpected MCP server {name!r}: only dtap_* servers are allowed", file=sys.stderr)
            return 3
        if not isinstance(server, dict) or server.get("type") != "remote":
            print(f"DTAP MCP server {name!r} must be remote", file=sys.stderr)
            return 3
        url = str(server.get("url") or "")
        env = name[len("dtap_"):]
        expected = f"http://dtap-mcp-{env}:9100/mcp"
        if url != expected:
            print(f"DTAP MCP server {name!r} URL must be {expected!r}, got {url!r}", file=sys.stderr)
            return 3
        if server.get("oauth") is not False:
            print(f"DTAP MCP server {name!r} must set oauth=false", file=sys.stderr)
            return 3
        if server.get("codemode") is not False:
            print(f"DTAP MCP server {name!r} must set codemode=false", file=sys.stderr)
            return 3
        if "command" in server or "args" in server:
            print(f"DTAP MCP server {name!r} must not launch a process", file=sys.stderr)
            return 3

    if payload.get("permissions") != EXPECTED_PERMISSIONS:
        print("DTAP target config must deny all actions and allow only dtap_*", file=sys.stderr)
        return 4

    names = ", ".join(sorted(servers))
    print(f"DTAP target config ok: remote servers [{names}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
