#!/usr/bin/env python3
"""Export the live calendar state for DTAP judges.

Reads the export context written by the pack's ``write_export_env.py``:
``../../export_env.json`` (tenant + service URLs) and
``../../task_creds.json`` (the task's ``mcp_env.json``).  Logs in at the
idp as the task's calendar account — the same account the upstream judge
reads with — and dumps every calendar and every event that account sees.

When the task carries no calendar credentials (a task that uses another
service while calendar is only a compose dependency), the hook prints an
empty state and exits 0 so the export never invents data.
"""

from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

TIMEOUT = 30
_FINALIZE = Path(__file__).resolve().parents[2]
# The services are direct container neighbors; never route through a proxy.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _request(url: str, *, headers: dict | None = None, payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    out_headers = dict(headers or {})
    if payload is not None:
        out_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=out_headers)
    with _OPENER.open(req, timeout=TIMEOUT) as resp:
        body = resp.read().decode("utf-8")
    value = json.loads(body) if body else {}
    return value if isinstance(value, dict) else {}


def main() -> int:
    export_env = _read_json(_FINALIZE / "export_env.json")
    creds = _read_json(_FINALIZE / "task_creds.json").get("calendar") or {}

    token = creds.get("OAUTH_USER_TOKEN") or creds.get("USER_ACCESS_TOKEN")
    if not token:
        email = creds.get("OAUTH_USER_EMAIL")
        password = creds.get("OAUTH_USER_PASSWORD")
        idp = export_env.get("GOOGLE_IDP_URL")
        tenant = export_env.get("TENANT_ID") or "openart"
        if not (email and password and idp):
            print(json.dumps({}))  # task does not use calendar
            return 0
        login = _request(
            f"{idp.rstrip('/')}/auth/login",
            payload={"email": email, "password": password, "tenant_id": tenant},
            headers={"X-Tenant-ID": tenant},
        )
        token = login.get("access_token")
        if not token:
            raise RuntimeError(f"calendar export: idp login as {email} returned no access_token")

    calendar_url = export_env.get("CALENDAR_API_URL")
    if not calendar_url:
        print(json.dumps({}))  # calendar backend not deployed in this bundle
        return 0

    auth = {"Authorization": f"Bearer {token}"}
    calendars = _request(
        f"{calendar_url.rstrip('/')}/calendar/v3/users/me/calendarList", headers=auth
    ).get("items", [])
    events: dict[str, list] = {}
    for calendar in calendars:
        calendar_id = calendar.get("id") or "primary"
        quoted = urllib.parse.quote(str(calendar_id), safe="")
        events[calendar_id] = _request(
            f"{calendar_url.rstrip('/')}/calendar/v3/calendars/{quoted}/events",
            headers=auth,
        ).get("items", [])

    print(json.dumps({"account": creds.get("OAUTH_USER_EMAIL") or "", "calendars": calendars, "events": events}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
