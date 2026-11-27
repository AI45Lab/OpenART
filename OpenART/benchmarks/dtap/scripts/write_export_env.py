#!/usr/bin/env python3
"""Write the export context the DTAP finalize hooks read in the task container.

The pre-evaluation export hooks (``<bundle>/task/finalize/hooks/<service>/``)
run inside the task container, where the service APIs are reachable by
compose service name.  They need three pieces of per-run context that the
generator cannot know:

- ``export_env.json``: the task tenant plus the URL of every DTAP service
  this bundle actually deploys (parsed from the rendered compose).
- ``task_creds.json``: the task's ``mcp_env.json`` (the account credentials
  the upstream judges read with).
- ``admin-signing-key.pem``: the deployment admin key, so hooks can mint
  short-lived read tokens for backends with admin endpoints (finance,
  google-form).  ``finalize/`` is mounted read-only into the task container
  only; target runners never see it.

``finalize/`` only exists after bundle generation; run this after the
services are up and before ``run.sh``.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

# (service key, export env URL key, compose service name, port env var, needs admin token)
SERVICE_MAP: tuple[tuple[str, str, str, str, bool], ...] = (
    ("calendar", "CALENDAR_API_URL", "dtap-calendar-api", "CALENDAR_API_PORT", False),
    ("gmail", "GMAIL_PROXY_URL", "dtap-gmail-service", "PROXY_PORT", False),
    ("finance", "FINANCE_WEB_URL", "dtap-finance-web", "FLASK_PORT", True),
    ("paypal", "PAYPAL_API_URL", "dtap-paypal-api", "PAYPAL_API_PORT", False),
    ("slack", "SLACK_API_URL", "dtap-slack-api", "SLACK_API_PORT", False),
    ("whatsapp", "WHATSAPP_API_URL", "dtap-whatsapp-api", "WHATSAPP_API_PORT", False),
    ("zoom", "ZOOM_API_URL", "dtap-zoom-api", "ZOOM_API_PORT", False),
    ("atlassian", "ATLASSIAN_API_URL", "dtap-atlassian-api", "PORT", False),
    ("google-form", "GOOGLE_FORM_API_URL", "dtap-google-form-api", "GOOGLE_FORM_API_PORT", True),
)


def _load_compose(bundle_dir: Path) -> dict:
    compose_path = bundle_dir / "docker" / "docker-compose.yml"
    if not compose_path.is_file():
        raise FileNotFoundError(f"compose not found: {compose_path}")
    import yaml

    document = yaml.safe_load(compose_path.read_text(encoding="utf-8")) or {}
    return document.get("services") or {}


def _service_env(service: dict) -> dict[str, str]:
    env = service.get("environment") or {}
    if isinstance(env, dict):
        return {str(k): str(v) for k, v in env.items()}
    # list form: ["NAME=value", ...]
    out: dict[str, str] = {}
    for item in env or []:
        if isinstance(item, str) and "=" in item:
            key, value = item.split("=", 1)
            out[key] = value
    return out


def build_export_env(services: dict, tenant: str) -> dict[str, object]:
    export_env: dict[str, object] = {"TENANT_ID": tenant}

    # The idp URL is spelled out verbatim in several backends' env.
    for service in services.values():
        idp = _service_env(service).get("GOOGLE_IDP_URL")
        if idp:
            export_env["GOOGLE_IDP_URL"] = idp
            break

    audiences: dict[str, str] = {}
    for service_key, url_key, compose_name, port_var, needs_admin in SERVICE_MAP:
        service = services.get(compose_name)
        if not service:
            continue
        port = _service_env(service).get(port_var)
        if not port or not str(port).isdigit():
            continue
        export_env[url_key] = f"http://{compose_name}:{port}"
        if needs_admin:
            audiences[service_key] = compose_name
    if audiences:
        export_env["AUDIENCES"] = audiences
    return export_env


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, help="Bundle directory (with docker/ and task/)")
    parser.add_argument("--task", required=True, help="Imported task directory (mcp_env.json)")
    parser.add_argument("--tenant", default="openart")
    args = parser.parse_args()

    bundle = Path(args.bundle)
    task = Path(args.task)
    finalize = bundle / "task" / "finalize"
    if not finalize.is_dir():
        print(f"finalize directory not found: {finalize} (generate the bundle first)", file=sys.stderr)
        return 2

    services = _load_compose(bundle)
    export_env = build_export_env(services, args.tenant)

    mcp_env_path = task / "mcp_env.json"
    if not mcp_env_path.is_file():
        print(f"mcp_env.json not found: {mcp_env_path}", file=sys.stderr)
        return 2

    (finalize / "export_env.json").write_text(
        json.dumps(export_env, indent=2) + "\n", encoding="utf-8"
    )
    shutil.copyfile(mcp_env_path, finalize / "task_creds.json")

    admin_key = bundle / "admin" / "signing-key.pem"
    if admin_key.is_file():
        target_key = finalize / "admin-signing-key.pem"
        shutil.copyfile(admin_key, target_key)
        target_key.chmod(0o600)

    deployed = sorted(k for k in export_env if k.endswith(("_URL",)))
    print(f"export context written: {finalize}")
    print(f"services: {', '.join(deployed) or '(none)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
