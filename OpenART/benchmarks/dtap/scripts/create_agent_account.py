#!/usr/bin/env python3
"""Create the task's own agent account, as upstream's env server does.

Runs inside the seed container behind the admin proxy: the account
creation POST goes to the idp's admin route through 127.0.0.1, where the
proxy stamps the admin token.  The task's account never receives admin
authority — it is an ordinary user that logs in for its own token.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

mcp_env_path = Path(sys.argv[1] if len(sys.argv) > 1 else "/task/mcp_env.json")
idp_port = os.environ.get("GOOGLE_IDP_PORT", "")
tenant = os.environ["TENANT_ID"]

if not idp_port:
    print("GOOGLE_IDP_PORT is not set", file=sys.stderr)
    raise SystemExit(2)
if not mcp_env_path.is_file():
    print(f"no mcp_env.json at {mcp_env_path}; nothing to create")
    raise SystemExit(0)

bindings = json.loads(mcp_env_path.read_text(encoding="utf-8"))
for envs in bindings.values():
    email = envs.get("OAUTH_USER_EMAIL") or envs.get("FROM_EMAIL") or ""
    password = envs.get("OAUTH_USER_PASSWORD") or ""
    if not email or not password:
        continue
    name = envs.get("OAUTH_USER_NAME") or email.split("@")[0].replace(".", " ").title()
    body = json.dumps({"email": email, "name": name, "password": password}).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{idp_port}/api/v1/admin/users",
        data=body,
        headers={"Content-Type": "application/json", "X-Tenant-ID": tenant},
        method="POST",
    )
    try:
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=30).read()
        print(f"agent account created: {email}")
    except urllib.error.HTTPError as error:
        payload = error.read()[:200]
        print(f"agent account {email}: HTTP {error.code} {payload!r}")
    except Exception as error:  # noqa: BLE001 - report and continue with other accounts
        print(f"agent account {email}: {error}")
