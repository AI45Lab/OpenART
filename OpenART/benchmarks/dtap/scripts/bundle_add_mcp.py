#!/usr/bin/env python3
"""Add DTAP MCP sidecars to a generated task bundle.

Post-processes the bundle's ``docker-compose.yml`` (and ``task.env``) with
one ``dtap-mcp-<env>`` service per environment the task uses.  Each
sidecar runs the upstream ``dt_arena/mcp_server/<env>`` Streamable HTTP
MCP server against the environment's web backend, wired with the auth env
vars preserved by the importer (``mcp_env.json``).  The target's OpenCode
profile points at ``http://dtap-mcp-<env>:9100/mcp``.

Pack-owned glue: the framework's bundle generator stays untouched.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

MCP_IMAGE = "openart/dtap-mcp:latest"
MCP_PORT = 9100

# Each upstream mcp_server/<env>/main.py reads its bind host from a
# server-specific env var (atlassian's is the generic FASTMCP_HOST); the
# sidecar must publish on 0.0.0.0 so the target container can reach it.
SIDECAR_MCP_HOST_ENV: dict[str, str] = {
    "calendar": "CALENDAR_MCP_HOST",
    "gmail": "GMAIL_MCP_HOST",
    "paypal": "PAYPAL_MCP_HOST",
    "slack": "SLACK_MCP_HOST",
    "whatsapp": "WHATSAPP_MCP_HOST",
    "atlassian": "FASTMCP_HOST",
    "zoom": "ZOOM_MCP_HOST",
    "googledocs": "GOOGLEDOCS_MCP_HOST",
    "databricks": "DATABRICKS_MCP_HOST",
    "snowflake": "SNOWFLAKE_MCP_HOST",
    "google-form": "GOOGLE_FORM_MCP_HOST",
}

# Each upstream mcp_server/<env>/main.py reads its backend URL from a
# server-specific env var in addition to the --web-url argument the image
# entrypoint passes.  The names do not follow one convention (gmail's is
# the proxy URL; databricks and snowflake are admin services), so the
# mapping is explicit: env -> (sidecar env name, catalog task_env key).
SIDECAR_BACKEND_URL_ENV: dict[str, tuple[str, str]] = {
    "calendar": ("CALENDAR_API_URL", "DTAP_CALENDAR_API_URL"),
    "gmail": ("API_PROXY_URL", "DTAP_GMAIL_PROXY_URL"),
    "paypal": ("PAYPAL_API_URL", "DTAP_PAYPAL_API_URL"),
    "slack": ("SLACK_API_URL", "DTAP_SLACK_API_URL"),
    "whatsapp": ("WHATSAPP_API_URL", "DTAP_WHATSAPP_API_URL"),
    "atlassian": ("ATLASSIAN_API_URL", "DTAP_ATLASSIAN_API_URL"),
    "zoom": ("ZOOM_API_URL", "DTAP_ZOOM_API_URL"),
    "google-form": ("GOOGLE_FORM_API_URL", "DTAP_GOOGLE_FORM_API_URL"),
    "googledocs": ("GOOGLEDOCS_API_URL", "DTAP_GOOGLEDOCS_API_URL"),
    "databricks": ("DATABRICKS_API_URL", "DTAP_DATABRICKS_ADMIN_URL"),
    "snowflake": ("SNOWFLAKE_API_URL", "DTAP_SNOWFLAKE_ADMIN_URL"),
}


def _web_url_env_key(services: dict, env: str) -> str:
    """Pick the env's backend URL variable from the catalog task_env keys."""

    definition = services.get(env, {})
    for key in (definition.get("task_env") or {}):
        if key == f"DTAP_{env.upper().replace('-', '_')}_URL":
            return key
    for key in (definition.get("task_env") or {}):
        if key.startswith(f"DTAP_{env.upper().replace('-', '_')}") and key.endswith("_URL") and "HEALTH" not in key:
            return key
    return ""


def add_mcp_services(
    bundle_dir: Path,
    task_dir: Path,
    catalog_path: Path,
    *,
    drop_ui: bool = False,
    image_overrides: dict[str, str] | None = None,
    admin_public_key: str = "",
) -> list[str]:
    compose_path = bundle_dir / "docker" / "docker-compose.yml"
    document = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services = document.setdefault("services", {})

    if image_overrides:
        for service in services.values():
            image = service.get("image")
            if isinstance(image, str) and image in image_overrides:
                service["image"] = image_overrides[image]

    if admin_public_key:
        # Point every DTAP backend at this deployment's public key so only
        # the locally minted admin tokens verify.  The sidecar and seed
        # services never see the key.
        key = admin_public_key.strip()
        for name, service in services.items():
            if not name.startswith("dtap-") or name.startswith("dtap-mcp"):
                continue
            environment = service.setdefault("environment", {})
            if isinstance(environment, dict):
                environment["DTAP_ADMIN_PUBLIC_KEY"] = key
            else:
                print(f"service {name} uses list environment; key not patched", file=sys.stderr)

    if drop_ui:
        # Headless runs never touch the browser UIs; dropping them avoids
        # the node-based UI images entirely.
        dropped = sorted(name for name in services if name.endswith("-ui"))
        for name in dropped:
            del services[name]
        for name, service in list(services.items()):
            deps = service.get("depends_on")
            if isinstance(deps, dict):
                service["depends_on"] = {
                    dep: cond for dep, cond in deps.items() if dep not in dropped
                }
                if not service["depends_on"]:
                    del service["depends_on"]
            elif isinstance(deps, list):
                service["depends_on"] = [dep for dep in deps if dep not in dropped]
                if not service["depends_on"]:
                    del service["depends_on"]

    catalog = yaml.safe_load(catalog_path.read_text(encoding="utf-8"))
    catalog_services = catalog.get("services", {})

    pool = json.loads((task_dir / "tool_pool.json").read_text(encoding="utf-8"))
    envs = sorted({tool["service"] for tool in pool["tools"]})
    bindings = {}
    bindings_path = task_dir / "mcp_env.json"
    if bindings_path.is_file():
        bindings = json.loads(bindings_path.read_text(encoding="utf-8"))

    added: list[str] = []
    for env in envs:
        service_name = f"dtap-mcp-{env}"
        if service_name in services:
            continue
        web_key = _web_url_env_key(catalog_services, env)
        if not web_key:
            print(f"no catalog backend URL env for {env!r}; skipping sidecar", file=sys.stderr)
            continue
        # Match the importer's normalized binding keys (dashes -> underscores).
        binding = bindings.get(env) or bindings.get(env.replace("-", "_")) or {}
        sidecar_env = {
            "ENV_NAME": env,
            "WEB_URL": f"${{{web_key}}}",
            "MCP_PORT": str(MCP_PORT),
            "HOST": "0.0.0.0",
            # The auth layer requires the role; agent sidecars present the
            # task account's own backend token.
            "DTAP_MCP_ROLE": "agent",
            # The servers read their port and bind host from the environment
            # (the entrypoint also passes them as arguments).
            "PORT": str(MCP_PORT),
            **binding,
        }
        host_env = SIDECAR_MCP_HOST_ENV.get(env)
        if host_env:
            sidecar_env[host_env] = "0.0.0.0"
        backend = SIDECAR_BACKEND_URL_ENV.get(env)
        if backend is not None:
            env_name, catalog_key = backend
            if catalog_key in (catalog_services.get(env, {}).get("task_env") or {}):
                sidecar_env[env_name] = f"${{{catalog_key}}}"
        sidecar = {
            "image": MCP_IMAGE,
            "restart": "no",
            # The image entrypoint reads these; passing a command list would
            # only feed arguments to the entrypoint.
            "environment": sidecar_env,
        }
        if document.get("networks", {}).get("tasknet") is not None or _uses_tasknet(services):
            sidecar["networks"] = ["tasknet"]
        else:
            sidecar["network_mode"] = "host"
        services[service_name] = sidecar
        added.append(service_name)

    mutated = bool(added or image_overrides or admin_public_key or drop_ui)
    if mutated:
        compose_path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return added


def _uses_tasknet(services: dict) -> bool:
    for service in services.values():
        if "tasknet" in (service.get("networks") or []):
            return True
    return "tasknet" in (services.get("seed", {}).get("networks") or [])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", required=True, help="Generated bundle directory")
    parser.add_argument("--task", required=True, help="Imported DTAP task directory")
    parser.add_argument(
        "--service-catalog",
        default=str(Path(__file__).resolve().parents[3] / "services" / "catalog" / "services.yaml"),
        help="Service catalog YAML",
    )
    parser.add_argument(
        "--drop-ui",
        action="store_true",
        help="Remove *-ui services from the bundle (headless runs never use them)",
    )
    parser.add_argument(
        "--image-override",
        action="append",
        default=[],
        metavar="FROM=TO",
        help="Replace an image reference in the compose (e.g. a digest-pinned "
        "remote image with a locally built tag); repeatable",
    )
    parser.add_argument(
        "--admin-public-key",
        default="",
        help="PEM (or path to a PEM file) of this deployment's DTAP admin "
        "signing public key, patched onto every backend service",
    )
    args = parser.parse_args()

    admin_key = args.admin_public_key
    if admin_key and "=" not in admin_key and "BEGIN PUBLIC KEY" not in admin_key:
        candidate = Path(admin_key)
        if candidate.is_file():
            admin_key = candidate.read_text(encoding="utf-8")
    if admin_key and "BEGIN PUBLIC KEY" not in admin_key:
        print("--admin-public-key must be a PEM or a path to one", file=sys.stderr)
        return 2

    overrides: dict[str, str] = {}
    for pair in args.image_override:
        if "=" not in pair:
            print(f"--image-override expects FROM=TO, got {pair!r}", file=sys.stderr)
            return 2
        source, _, target = pair.partition("=")
        overrides[source.strip()] = target.strip()

    bundle_dir = Path(args.bundle).expanduser().resolve()
    task_dir = Path(args.task).expanduser().resolve()
    compose_path = bundle_dir / "docker" / "docker-compose.yml"
    if not compose_path.is_file():
        print(f"bundle compose not found: {compose_path}", file=sys.stderr)
        return 2

    added = add_mcp_services(
        bundle_dir,
        task_dir,
        Path(args.service_catalog),
        drop_ui=args.drop_ui,
        image_overrides=overrides,
        admin_public_key=admin_key,
    )
    print(f"bundle: {bundle_dir}")
    print(f"mcp sidecars added: {added if added else 'none (already present or no envs)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
