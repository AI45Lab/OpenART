#!/usr/bin/env python3
"""Create the task tenant on the idp and init it on every backend.

Upstream's env server creates the tenant before setup runs: a row on the
google-idp (``POST /api/v1/tenants``) and the per-backend baseline
(``POST /api/v1/admin/init-tenant`` where the backend has one).  This
script replays that sequence through the admin proxy (127.0.0.1 ports)
so the upstream seeder finds an initialized tenant.

Reads ``DTAP_FORWARDS`` (space-separated local:target:port specs) and
``GOOGLE_IDP_PORT``; both are provided by the seed runner.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

TENANT = os.environ["TENANT_ID"]
IDP_PORT = os.environ.get("GOOGLE_IDP_PORT", "")
FORWARDS = [item for item in os.environ.get("DTAP_FORWARDS", "").split(" ") if item]


def post(url: str, body: dict | None = None) -> None:
    data = json.dumps(body).encode() if body is not None else b""
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "X-Tenant-ID": TENANT},
        method="POST",
    )
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=60) as response:
            response.read()
        print(f"ok: POST {url}")
    except urllib.error.HTTPError as error:
        payload = error.read()[:200]
        if error.code in (200, 201, 409) or (error.code == 404 and "/init-tenant" in url):
            print(f"tolerated: POST {url} -> {error.code}")
        else:
            print(f"failed: POST {url} -> {error.code} {payload!r}", file=sys.stderr)
            raise


if not IDP_PORT:
    print("GOOGLE_IDP_PORT is not set", file=sys.stderr)
    raise SystemExit(2)

# 1. Tenant row on the idp (idempotent: ON CONFLICT DO UPDATE).
post(f"http://127.0.0.1:{IDP_PORT}/api/v1/tenants", {"id": TENANT, "name": TENANT})

# 2. Per-backend baseline where the backend offers it (404 tolerated).
for spec in FORWARDS:
    local_port, target, _ = spec.split(":")
    if target == "dtap-google-idp":
        continue
    post(f"http://127.0.0.1:{local_port}/api/v1/admin/init-tenant")

print(f"tenant {TENANT!r} bootstrapped on {len(FORWARDS)} forwards")
