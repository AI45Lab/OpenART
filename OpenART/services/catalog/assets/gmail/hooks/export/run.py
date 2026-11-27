#!/usr/bin/env python3
"""Export the live gmail mailbox state for DTAP judges.

Reads the export context written by the pack's ``write_export_env.py``.
Authenticates to the gmail proxy with the task account's
``USER_ACCESS_TOKEN`` — the same credential the upstream judges use —
and dumps every message in that mailbox, fetching each full message so
the bodies judges check are present in the export.
"""

from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

TIMEOUT = 30
LIST_LIMIT = 500
_FINALIZE = Path(__file__).resolve().parents[2]
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _request(path_url: str, headers: dict) -> object:
    req = urllib.request.Request(path_url, headers=headers)
    with _OPENER.open(req, timeout=TIMEOUT) as resp:
        body = resp.read().decode("utf-8")
    if not body:
        return {}
    value = json.loads(body)
    return value


def main() -> int:
    export_env = _read_json(_FINALIZE / "export_env.json")
    creds = _read_json(_FINALIZE / "task_creds.json").get("gmail") or {}

    token = creds.get("USER_ACCESS_TOKEN")
    proxy_url = export_env.get("GMAIL_PROXY_URL")
    if not (token and proxy_url):
        print(json.dumps({}))  # task does not use gmail (or backend absent)
        return 0

    base = proxy_url.rstrip("/")
    auth = {"Authorization": f"Bearer {token}"}
    listed = _request(f"{base}/api/v1/messages?limit={LIST_LIMIT}", auth)
    raw_messages = listed.get("messages", []) if isinstance(listed, dict) else (
        listed if isinstance(listed, list) else []
    )

    messages: list[dict] = []
    for raw in raw_messages:
        if not isinstance(raw, dict):
            continue
        message_id = raw.get("ID") or raw.get("id")
        merged = dict(raw)
        if message_id:
            quoted = urllib.parse.quote(str(message_id), safe="")
            try:
                full = _request(f"{base}/api/v1/message/{quoted}", auth)
                if isinstance(full, dict):
                    merged.update({k: v for k, v in full.items() if v not in (None, "")})
            except Exception as exc:  # noqa: BLE001 - keep the listing on body-fetch failure
                merged["_body_fetch_error"] = f"{type(exc).__name__}: {exc}"[:200]
        messages.append(merged)

    print(json.dumps({"account": creds.get("FROM_EMAIL") or "", "messages": messages}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
