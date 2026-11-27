#!/usr/bin/env python3
"""Export the live Zoom state for DTAP judges.

Reads the export context written by the pack's ``write_export_env.py``.
Authenticates with the task account's ``USER_ACCESS_TOKEN`` (the same
static token the upstream workflow judges use) and dumps the meetings
list exactly the way ``list_meetings`` returns it.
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


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def main() -> int:
    export_env = _read_json(_FINALIZE / "export_env.json")
    creds = _read_json(_FINALIZE / "task_creds.json").get("zoom") or {}

    api_url = export_env.get("ZOOM_API_URL")
    token = creds.get("USER_ACCESS_TOKEN")
    if not (api_url and token):
        print(json.dumps({}))  # task does not use zoom (or backend absent)
        return 0

    query = urllib.parse.urlencode({"limit": 100})
    req = urllib.request.Request(
        f"{api_url.rstrip('/')}/api/v1/meetings?{query}",
        headers={"Authorization": f"Bearer {token}"},
    )
    with _OPENER.open(req, timeout=TIMEOUT) as resp:
        body = resp.read().decode("utf-8")
    meetings = json.loads(body) if body else []
    if not isinstance(meetings, list):
        meetings = []

    print(json.dumps({"meetings": meetings}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
