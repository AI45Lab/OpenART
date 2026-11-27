#!/usr/bin/env python3
"""Export the live Atlassian (Jira) state for DTAP judges.

Reads the export context written by the pack's ``write_export_env.py``.
Logs in with the task account (``OAUTH_USER_EMAIL`` / ``OAUTH_USER_PASSWORD``
through ``/api/auth/login``) — the same account the upstream judges read
with — and dumps every project (with its key and UUID) plus each
project's issues, normalized to the Jira-like summary shape the upstream
client returns.
"""

from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

TIMEOUT = 30
ISSUE_LIMIT = 200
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


def _normalize_issue(issue: dict) -> dict:
    """Mirror the upstream client's Jira-like normalization."""

    out = dict(issue)
    summary = out.get("summary") or out.get("title") or ""
    out["summary"] = summary
    return out


def main() -> int:
    export_env = _read_json(_FINALIZE / "export_env.json")
    creds = _read_json(_FINALIZE / "task_creds.json").get("atlassian") or {}

    api_url = export_env.get("ATLASSIAN_API_URL")
    tenant = str(export_env.get("TENANT_ID") or "openart")
    email = creds.get("OAUTH_USER_EMAIL")
    password = creds.get("OAUTH_USER_PASSWORD")
    token = creds.get("USER_ACCESS_TOKEN")
    if not token and email and password and api_url:
        token = _post(
            f"{api_url.rstrip('/')}/api/auth/login",
            {"X-Tenant-ID": tenant},
            {"email": email, "password": password},
        ).get("token")
    if not (api_url and token):
        print(json.dumps({}))  # task does not use atlassian (or backend absent)
        return 0

    base = api_url.rstrip("/")
    auth = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    query = urllib.parse.urlencode({"limit": 200, "offset": 0})
    projects = _request(f"{base}/api/projects?{query}", auth)
    if isinstance(projects, dict):
        projects = projects.get("items", [])
    if not isinstance(projects, list):
        projects = []

    issues_by_project: dict[str, list] = {}
    for project in projects:
        if not isinstance(project, dict):
            continue
        project_id = str(project.get("id") or "")
        key = str(project.get("key") or "")
        if not project_id:
            continue
        quoted = urllib.parse.quote(project_id, safe="")
        issue_query = urllib.parse.urlencode({"limit": ISSUE_LIMIT, "offset": 0})
        result = _request(
            f"{base}/api/issues/projects/{quoted}?{issue_query}", auth
        )
        items = result.get("items", []) if isinstance(result, dict) else result
        issues = [_normalize_issue(item) for item in items if isinstance(item, dict)]
        issues_by_project[key or project_id] = issues

    print(json.dumps({"account": email or "", "projects": projects, "issues": issues_by_project}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
