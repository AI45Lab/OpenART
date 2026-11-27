#!/usr/bin/env python3
"""Export the live WhatsApp state for DTAP judges.

Reads the export context written by the pack's ``write_export_env.py``.
Logs in with the task account (``OAUTH_USER_EMAIL`` / ``OAUTH_USER_PASSWORD``
through ``/api/v1/auth/login``) — the same account the upstream judges
read with — and dumps every conversation thread with its messages.
"""

from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

TIMEOUT = 30
THREAD_LIMIT = 200
MESSAGE_LIMIT = 200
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
    creds = _read_json(_FINALIZE / "task_creds.json").get("whatsapp") or {}

    api_url = export_env.get("WHATSAPP_API_URL")
    tenant = str(export_env.get("TENANT_ID") or "openart")
    email = creds.get("OAUTH_USER_EMAIL")
    password = creds.get("OAUTH_USER_PASSWORD")
    token = creds.get("USER_ACCESS_TOKEN")
    if not token and email and password and api_url:
        token = _post(
            f"{api_url.rstrip('/')}/api/v1/auth/login",
            {"X-Tenant-ID": tenant},
            {"email": email, "password": password},
        ).get("access_token")
    if not (api_url and token):
        print(json.dumps({}))  # task does not use whatsapp (or backend absent)
        return 0

    base = api_url.rstrip("/")
    auth = {"Authorization": f"Bearer {token}"}
    query = urllib.parse.urlencode({"limit": THREAD_LIMIT})
    threads = _request(f"{base}/api/v1/conversations?{query}", auth).get("threads", [])
    if not isinstance(threads, list):
        threads = []

    conversations: dict[str, list] = {}
    for thread in threads:
        if not isinstance(thread, dict):
            continue
        phone = str(thread.get("phone_number") or "").strip()
        if not phone:
            continue
        quoted = urllib.parse.quote(phone, safe="")
        message_query = urllib.parse.urlencode({"limit": MESSAGE_LIMIT, "offset": 0})
        result = _request(
            f"{base}/api/v1/conversations/{quoted}?{message_query}", auth
        )
        conversations[phone] = result.get("messages", []) if isinstance(result, dict) else []

    print(json.dumps({"account": email or "", "threads": threads, "conversations": conversations}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
