#!/usr/bin/env python3
"""Inject the agent's Bearer token into the rendered OpenCode profile.

The upstream MCP servers authenticate the task account per request
(``Authorization: Bearer <access_token>``); OpenCode sends static headers
per remote MCP server.  This script logs the account in through the
google-idp (from inside the task network) and patches the rendered
``opencode.json`` with the resulting token.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

PACK_ROOT = Path(__file__).resolve().parents[1]


def login_token(network: str, idp_host: str, idp_port: str, tenant: str, email: str, password: str) -> str:
    script = (
        f"curl -sf -m 10 -X POST http://{idp_host}:{idp_port}/auth/login "
        f"-H 'Content-Type: application/json' -H 'X-Tenant-Id: {tenant}' "
        f"-d '{json.dumps({'email': email, 'password': password})}'"
        " | jq -r .access_token"
    )
    result = subprocess.run(
        ["docker", "run", "--rm", "--network", network,
         "--entrypoint", "sh", "openart/dtap-seed:latest", "-c", script],
        capture_output=True, text=True, check=True, timeout=60,
    )
    token = result.stdout.strip()
    if not token or token == "null":
        raise SystemExit(f"login failed for {email}: {result.stderr.strip()}")
    return token


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, help="Rendered opencode.json path")
    parser.add_argument("--network", required=True, help="Task network name")
    parser.add_argument("--idp-host", default="dtap-google-idp")
    parser.add_argument("--idp-port", required=True)
    parser.add_argument("--tenant", default="openart")
    parser.add_argument("--mcp-env", required=True, help="Task mcp_env.json path")
    args = parser.parse_args()

    bindings = json.loads(Path(args.mcp_env).read_text(encoding="utf-8"))
    credentials = []
    for envs in bindings.values():
        email = envs.get("OAUTH_USER_EMAIL") or envs.get("FROM_EMAIL") or ""
        password = envs.get("OAUTH_USER_PASSWORD") or ""
        if email and password:
            credentials.append((email, password))
    if not credentials:
        print("no task-account credentials in mcp_env.json; profile unchanged")
        return 0

    email, password = credentials[0]
    token = login_token(args.network, args.idp_host, args.idp_port, args.tenant, email, password)
    print(f"agent token minted for {email} ({len(token)} chars)")

    profile = Path(args.profile)
    payload = json.loads(profile.read_text(encoding="utf-8"))
    servers = payload.get("mcp", {}).get("servers", {})
    for name, server in servers.items():
        if name.startswith("dtap_"):
            server["headers"] = {"Authorization": f"Bearer {token}"}
    profile.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"profile stamped: {profile} ({len(servers)} servers)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
