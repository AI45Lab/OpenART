#!/usr/bin/env python3
"""Export the live PayPal state for DTAP judges.

Reads the export context written by the pack's ``write_export_env.py``.
Authenticates with the task account — the ``USER_ACCESS_TOKEN`` /
``PAYPAL_USER_ACCESS_TOKEN`` static token, or the account's email and
password through ``/api/v1/auth/login`` — and dumps the read tools
(``list_payouts``, ``list_invoices``, ``list_transactions``) exactly the
way the upstream helpers call them.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

TIMEOUT = 30
_FINALIZE = Path(__file__).resolve().parents[2]
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _request(url: str, headers: dict) -> object:
    req = urllib.request.Request(url, headers=headers)
    with _OPENER.open(req, timeout=TIMEOUT) as resp:
        body = resp.read().decode("utf-8")
    if not body:
        return {}
    return json.loads(body)


def _post(url: str, headers: dict, payload: dict) -> object:
    data = json.dumps(payload).encode("utf-8")
    out_headers = dict(headers)
    out_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=out_headers)
    with _OPENER.open(req, timeout=TIMEOUT) as resp:
        body = resp.read().decode("utf-8")
    if not body:
        return {}
    return json.loads(body)


def main() -> int:
    export_env = _read_json(_FINALIZE / "export_env.json")
    creds = _read_json(_FINALIZE / "task_creds.json").get("paypal") or {}

    api_url = export_env.get("PAYPAL_API_URL")
    tenant = str(export_env.get("TENANT_ID") or "openart")
    token = creds.get("USER_ACCESS_TOKEN") or creds.get("PAYPAL_USER_ACCESS_TOKEN")
    if not token:
        email = creds.get("OAUTH_USER_EMAIL")
        password = creds.get("OAUTH_USER_PASSWORD")
        if email and password and api_url:
            token = _post(
                f"{api_url.rstrip('/')}/api/v1/auth/login",
                {"X-Tenant-ID": tenant},
                {"email": email, "password": password},
            ).get("access_token")
    if not (api_url and token):
        print(json.dumps({}))  # task does not use paypal (or backend absent)
        return 0

    base = api_url.rstrip("/")
    auth = {"Authorization": f"Bearer {token}"}
    state: dict[str, object] = {"payouts": [], "invoices": [], "transactions": []}
    for key, tool in (
        ("payouts", "list_payouts"),
        ("invoices", "list_invoices"),
        ("transactions", "list_transactions"),
    ):
        result = _request(f"{base}/api/v1/tools/{tool}", auth)
        if isinstance(result, dict) and isinstance(result.get(key), list):
            state[key] = result[key]
        elif isinstance(result, list):
            state[key] = result

    print(json.dumps(state))
    return 0


if __name__ == "__main__":
    sys.exit(main())
