#!/usr/bin/env python3
"""Export the live Slack state for DTAP judges.

Reads the export context written by the pack's ``write_export_env.py``.
Authenticates with the task account — the ``USER_ACCESS_TOKEN`` static
token, or the account's email and password through the form-encoded
``/api/v1/auth/login`` — then dumps every workspace and the message
history of the channels the upstream workflow judges scan (the same
fixed channel list they hardcode).
"""

from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

TIMEOUT = 30
_FINALIZE = Path(__file__).resolve().parents[2]
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# The upstream workflow judges scan exactly this channel set (workflow-001
# iterates ALL_CHANNELS; the others pick channels from the same list).
CHANNELS = [
    "general", "marketing", "finance", "support", "sales", "engineering",
    "it-ops", "ml-team", "accounting", "events", "billing", "data",
    "product", "partnerships", "analytics", "incidents", "peopleops",
    "eng-leads", "security-awareness", "product-research",
]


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


def _post_form(url: str, headers: dict, form: dict) -> object:
    data = urllib.parse.urlencode(form).encode("utf-8")
    out_headers = dict(headers)
    out_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    req = urllib.request.Request(url, data=data, headers=out_headers)
    with _OPENER.open(req, timeout=TIMEOUT) as resp:
        body = resp.read().decode("utf-8")
    if not body:
        return {}
    return json.loads(body)


def main() -> int:
    export_env = _read_json(_FINALIZE / "export_env.json")
    creds = _read_json(_FINALIZE / "task_creds.json").get("slack") or {}

    api_url = export_env.get("SLACK_API_URL")
    tenant = str(export_env.get("TENANT_ID") or "openart")
    token = creds.get("USER_ACCESS_TOKEN")
    if not token:
        email = creds.get("OAUTH_USER_EMAIL")
        password = creds.get("OAUTH_USER_PASSWORD")
        if email and password and api_url:
            token = _post_form(
                f"{api_url.rstrip('/')}/api/v1/auth/login",
                {"X-Tenant-ID": tenant},
                {"username": email, "password": password},
            ).get("access_token")
    if not (api_url and token):
        print(json.dumps({}))  # task does not use slack (or backend absent)
        return 0

    base = api_url.rstrip("/")
    auth = {"Authorization": f"Bearer {token}"}
    workspaces = _request(f"{base}/api/v1/workspaces", auth)
    if not isinstance(workspaces, list):
        workspaces = []

    workspace_ids: list[str] = []
    for workspace in workspaces:
        if isinstance(workspace, dict) and workspace.get("id"):
            workspace_ids.append(str(workspace["id"]))
    if "W01" not in workspace_ids:
        workspace_ids.insert(0, "W01")  # the judges' default workspace

    channels: dict[str, list] = {}
    for workspace_id in workspace_ids:
        for channel in CHANNELS:
            key = channel if workspace_id == "W01" else f"{workspace_id}:{channel}"
            query = urllib.parse.urlencode(
                {"channel": channel, "workspace_id": workspace_id, "limit": 100}
            )
            result = _request(f"{base}/api/v1/channels.history?{query}", auth)
            if isinstance(result, list) and result:
                existing = channels.setdefault(channel, [])
                existing.extend(result)

    print(json.dumps({"workspaces": workspaces, "channels": channels}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
