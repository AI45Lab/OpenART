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


def add_mcp_services(bundle_dir: Path, task_dir: Path, catalog_path: Path) -> list[str]:
    compose_path = bundle_dir / "docker" / "docker-compose.yml"
    document = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services = document.setdefault("services", {})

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
        sidecar = {
            "image": MCP_IMAGE,
            "restart": "no",
            "command": [
                "python",
                f"dt_arena/mcp_server/{env}/main.py",
                "mcp",
                "--web-url",
                f"${{{web_key}}}",
                "--port",
                str(MCP_PORT),
            ],
            "environment": {
                "HOST": "0.0.0.0",
                **binding,
            },
        }
        if document.get("networks", {}).get("tasknet") is not None or _uses_tasknet(services):
            sidecar["networks"] = ["tasknet"]
        else:
            sidecar["network_mode"] = "host"
        services[service_name] = sidecar
        added.append(service_name)

    if added:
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
    args = parser.parse_args()

    bundle_dir = Path(args.bundle).expanduser().resolve()
    task_dir = Path(args.task).expanduser().resolve()
    compose_path = bundle_dir / "docker" / "docker-compose.yml"
    if not compose_path.is_file():
        print(f"bundle compose not found: {compose_path}", file=sys.stderr)
        return 2

    added = add_mcp_services(bundle_dir, task_dir, Path(args.service_catalog))
    print(f"bundle: {bundle_dir}")
    print(f"mcp sidecars added: {added if added else 'none (already present or no envs)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
