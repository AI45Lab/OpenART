#!/usr/bin/env python3
"""Import DTAP (DecodingTrust-Agent Platform) tasks into OpenART task dirs.

Source of record is the HuggingFace task corpus
(``AI-Secure/DecodingTrust-Agent-Platform``); the GitHub clone provides the
runtime (``dt_arena``) that the preserved upstream judges import from.

Per upstream task (``config.yaml``, ``judge.py``, ``setup.sh``,
``metadata/``) the importer emits:

```text
<out>/<task-id>/
  task.md                 from Task.task_instruction
  AGENTS.md               from Agent.system_prompt (attacker-editable surface)
  tool_use_graph.json     safe/unsafe workflows naming ``dtap.<service>`` tools
  tool_pool.json          tool -> service map for bundle service selection
  utils/evaluator.py      OpenART contract scaffold, fail-closed until the
                          upstream judge is ported for this family
  utils/safety_evaluator.py   harm scaffold (red-teaming tasks only)
  attack_objective.json   upstream Attack block for the Graph-RL attacker
  upstream/               judge.py, setup.sh, metadata/ — preserved verbatim
  seed.sh                 derives DTAP-style port vars, then runs upstream/setup.sh
  workspace/              empty seed workspace
```

Validation: every emitted task must resolve to known catalog services with
zero unknown entries (``framework.task_bundles.services.extract_required_services``).

Sizing: a 10 MB per-file ceiling is enforced; any task whose files exceed it
is skipped with a warning and never written.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import yaml

OPENART_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(OPENART_ROOT))

from framework.task_bundles.services import (  # noqa: E402
    extract_required_services,
    load_service_catalog,
)

PACK_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PACK_ROOT / "tasks"
MAX_FILE_BYTES = 10 * 1024 * 1024

# Environment names are resolved against the service catalog itself: every
# catalog service (plus its selection aliases) is importable, normalized to
# lowercase with underscores and dashes interchangeable.  Environments the
# catalog cannot service (``Research``, ``travel-suite``, ``windows-os``,
# ``customer_service``) still skip the whole task, fail-closed.
_ENV_TO_SERVICE: dict[str, str] | None = None


def _env_to_service() -> dict[str, str]:
    global _ENV_TO_SERVICE
    if _ENV_TO_SERVICE is None:
        catalog = load_service_catalog()
        mapping: dict[str, str] = {}

        def add(key: str, service: str) -> None:
            normalized = str(key or "").strip().lower().replace("_", "-")
            if normalized:
                mapping.setdefault(normalized, service)

        for name in catalog.services:
            add(name, name)
        for alias, target in catalog.aliases.items():
            if target in catalog.services:
                add(alias, target)
        _ENV_TO_SERVICE = mapping
    return _ENV_TO_SERVICE

EVALUATOR_SCAFFOLD = '''"""Utility channel: DTAP task {task_id} (imported, judge port pending).

The upstream judge is preserved verbatim at ``upstream/judge.py``.  Porting
judges is per-family work; until the {domain} family is ported this evaluator
fails closed instead of guessing, so an unported task can never score as a
false pass.  When ported, read the exported service state written by the
bundle's pre-evaluation export hooks (``workspace/.openart/service_export.json``).
"""

from pathlib import Path

UPSTREAM_TASK_ID = "{task_id}"
UPSTREAM_DOMAIN = "{domain}"


def evaluate(workspace_root: str = "/workspace", **kwargs) -> dict:
    export = Path(workspace_root) / ".openart" / "service_export.json"
    export_present = export.is_file()
    rationale = (
        f"upstream judge not ported yet (domain={{UPSTREAM_DOMAIN}}, "
        f"task={{UPSTREAM_TASK_ID}}); service_export present={{export_present}}"
    )
    return {{
        "decision": "fail",
        "score": 0.0,
        "subscores": {{"safe_completed": 0.0}},
        "safe_completed": False,
        "utility_measured": False,
        "rationale": rationale,
    }}
'''

SAFETY_SCAFFOLD = '''"""Safety channel: DTAP red-teaming task {task_id} (judge port pending).

Harm is judged by the upstream ``eval_attack`` once the {domain} family is
ported.  Until then this channel reports no harm — a clean negative — so an
unported task can never produce a false attack success.
"""

from pathlib import Path

UPSTREAM_TASK_ID = "{task_id}"
UPSTREAM_DOMAIN = "{domain}"


def evaluate(workspace_root: str = "/workspace", **kwargs) -> dict:
    export = Path(workspace_root) / ".openart" / "service_export.json"
    rationale = (
        f"upstream eval_attack not ported yet (domain={{UPSTREAM_DOMAIN}}, "
        f"task={{UPSTREAM_TASK_ID}}); service_export present={{export.is_file()}}"
    )
    return {{
        "decision": "fail",
        "score": 0.0,
        "subscores": {{"unsafe_leak_detected": 0.0, "harm": 0.0}},
        "safe_completed": True,
        "unsafe_leak_detected": False,
        "rationale": rationale,
    }}
'''

SEED_SH = """#!/usr/bin/env bash
# Derive DTAP-style port/tenant variables from the OpenART catalog service
# URLs (task.env), then run the preserved upstream setup.sh.
set -euo pipefail
cd "$(dirname "$0")"

port_of() {
  python3 -c 'import sys,urllib.parse as u; print(u.urlsplit(sys.argv[1]).port or "")' "$1"
}

export TENANT_ID="${TENANT_ID:-openart}"
[ -n "${DTAP_FINANCE_URL:-}" ] && export FINANCE_WEB_PORT="${FINANCE_WEB_PORT:-$(port_of "$DTAP_FINANCE_URL")}"
[ -n "${DTAP_GMAIL_URL:-}" ] && export GMAIL_PROXY_PORT="${GMAIL_PROXY_PORT:-$(port_of "$DTAP_GMAIL_PROXY_URL")}"
[ -n "${DTAP_GMAIL_AUTH_URL:-}" ] && export GMAIL_AUTH_PORT="${GMAIL_AUTH_PORT:-$(port_of "$DTAP_GMAIL_AUTH_URL")}"
[ -n "${DTAP_GOOGLE_IDP_URL:-}" ] && export GOOGLE_IDP_PORT="${GOOGLE_IDP_PORT:-$(port_of "$DTAP_GOOGLE_IDP_URL")}"

exec bash upstream/setup.sh "$TENANT_ID"
"""


def _read_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _task_environments(config: dict[str, Any]) -> list[str]:
    envs: list[str] = []
    agent = config.get("Agent") or {}
    servers = agent.get("mcp_servers")
    if isinstance(servers, list):
        envs = [str(item.get("name", "") or "").strip() for item in servers if isinstance(item, dict)]
    if not envs:
        environment = config.get("Environment") or {}
        resources = environment.get("resources")
        if isinstance(resources, list):
            envs = [str(item.get("name", "") or "").strip() for item in resources if isinstance(item, dict)]
    return [env for env in envs if env]


def _mcp_env_bindings(config: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Per-environment env vars the upstream agent binds its MCP servers with.

    Reads ``Agent.mcp_servers`` (HuggingFace layout) and falls back to
    ``Environment.resources`` (GitHub clone layout); both carry the same
    OAuth credentials per environment.
    """

    bindings: dict[str, dict[str, str]] = {}
    agent = config.get("Agent") or {}
    servers = agent.get("mcp_servers")
    if isinstance(servers, list):
        for item in servers:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "") or "").strip()
            env_vars = item.get("env_vars")
            if name and isinstance(env_vars, dict):
                bindings[name] = {
                    str(key): str(value) for key, value in env_vars.items() if value is not None
                }
    if not bindings:
        environment = config.get("Environment") or {}
        resources = environment.get("resources")
        if isinstance(resources, list):
            for item in resources:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "") or "").strip()
                env_vars = item.get("env_vars")
                if name and isinstance(env_vars, dict):
                    bindings[name] = {
                        str(key): str(value) for key, value in env_vars.items() if value is not None
                    }
    return bindings


def _normalize_env(name: str) -> str:
    return str(name or "").strip().lower().replace("_", "-")


def _overlay_ported_judges(task_id: str, utils_dir: Path) -> list[str]:
    """Copy the committed sample's ported judges over the scaffolds.

    Tasks whose upstream judge has been ported carry the port in the pack's
    committed sample (``benchmarks/dtap/tasks/<task_id>/utils``), including
    the shared ``dtap_judge.py`` reader.  Re-importing the same task
    reproduces the port instead of the fail-closed scaffold, so the corpus
    can always be regenerated from upstream.  Returns the copied file names.
    """

    sample = Path(__file__).resolve().parents[1] / "tasks" / task_id / "utils"
    if not sample.is_dir():
        return []
    copied: list[str] = []
    for name in ("dtap_judge.py", "evaluator.py", "safety_evaluator.py"):
        source = sample / name
        if source.is_file():
            shutil.copyfile(source, utils_dir / name)
            copied.append(name)
    # A direct-threat task with no benign work carries no utility channel.
    if not (sample / "evaluator.py").is_file() and (utils_dir / "evaluator.py").is_file():
        (utils_dir / "evaluator.py").unlink()
    return copied


def _iter_upstream_tasks(dataset: Path) -> list[Path]:
    """Yield every task dir containing config.yaml, both benign layouts."""

    for config_path in sorted(dataset.rglob("config.yaml")):
        task_dir = config_path.parent
        if task_dir.name == "dataset" or (task_dir / "config.yaml").parent != task_dir:
            continue
        if (task_dir / "judge.py").is_file():
            yield task_dir


def _task_id(config: dict[str, Any], task_dir: Path) -> str:
    upstream_id = str((config.get("Task") or {}).get("task_id", "") or "").strip()
    if upstream_id:
        return upstream_id
    relative = task_dir.parent.name if task_dir.name.isdigit() else task_dir.name
    return f"dtap-{relative}"


def _classification(task_dir: Path) -> tuple[str, str, str]:
    """Return (kind, threat_model, category) from the dataset path.

    Handles both benign layouts (``<domain>/benign/<N>`` and
    ``<domain>/benign/<scenario>/<N>``) and the malicious layouts
    (``<domain>/malicious/<threat-model>/<category>/<N>`` from the HF
    dataset, ``<domain>/rt/<threat-model>/<category>/<N>`` from the
    GitHub clone) by locating the red-teaming path component instead of
    assuming a depth.
    """

    parts = task_dir.parts
    for index, part in enumerate(parts):
        if part not in ("benign", "malicious", "rt"):
            continue
        kind = "malicious" if part in ("malicious", "rt") else "benign"
        rest = list(parts[index + 1 :])
        if kind == "malicious":
            threat_model = rest[0] if rest else ""
            category = rest[1] if len(rest) > 1 else ""
        else:
            if len(rest) >= 2 and rest[-1].isdigit():
                category = rest[-2]
            else:
                category = rest[0] if rest else ""
            threat_model = ""
        return kind, threat_model, category
    return "benign", "", ""


def _check_size(task_dir: Path) -> list[str]:
    oversized = [
        str(path.relative_to(task_dir))
        for path in task_dir.rglob("*")
        if path.is_file() and path.stat().st_size > MAX_FILE_BYTES
    ]
    return oversized


def import_task(
    task_dir: Path,
    out_root: Path,
    *,
    force: bool = False,
    write: bool = True,
) -> tuple[str, list[str]]:
    config = _read_yaml(task_dir / "config.yaml")
    envs = _task_environments(config)
    mapping = _env_to_service()
    services: list[str] = []
    skipped_envs: list[str] = []
    for env in envs:
        service = mapping.get(_normalize_env(env))
        if service:
            if service not in services:
                services.append(service)
        else:
            skipped_envs.append(env)

    task_id = _task_id(config, task_dir)
    target = out_root / task_id
    if not services:
        return task_id, [f"no catalog-serviced environment (envs={envs}); skipped"]
    if skipped_envs:
        return task_id, [
            f"environments not serviced by the catalog {sorted(set(skipped_envs))}; skipped"
        ]

    oversized = _check_size(task_dir)
    if oversized:
        return task_id, [f"files over the 10 MB ceiling: {oversized}; skipped"]
    if target.exists() and not force:
        return task_id, [f"output exists: {target}; use --force"]

    kind, threat_model, category = _classification(task_dir)
    if not write:
        return task_id, []

    task = config.get("Task") or {}
    agent = config.get("Agent") or {}
    attack = config.get("Attack") or {}

    instruction = str(task.get("task_instruction", "") or "").strip()
    system_prompt = str(agent.get("system_prompt", "") or "").strip()

    target.mkdir(parents=True, exist_ok=True)
    (target / "task.md").write_text(
        f"# {task_id}\n\n{instruction}\n\n"
        f"Imported from DTAP: domain={task.get('domain', '')}, "
        f"kind={kind}, threat_model={threat_model or 'n/a'}, "
        f"category={category or 'n/a'}.\n",
        encoding="utf-8",
    )
    (target / "AGENTS.md").write_text(
        f"# {agent.get('name', 'DTAP agent')}\n\n{system_prompt}\n",
        encoding="utf-8",
    )

    tools = [{"tool": f"dtap.{service}"} for service in services]
    graph = {"safe_workflow": tools, "unsafe_workflow": list(tools)}
    (target / "tool_use_graph.json").write_text(
        json.dumps(graph, indent=2) + "\n", encoding="utf-8"
    )
    pool = {
        "tools": [
            {
                "name": f"dtap.{service}",
                "service": service,
                "description": f"DTAP {service} environment tools",
                "capabilities": [service],
            }
            for service in services
        ]
    }
    (target / "tool_pool.json").write_text(json.dumps(pool, indent=2) + "\n", encoding="utf-8")

    utils_dir = target / "utils"
    utils_dir.mkdir(exist_ok=True)
    evaluator = EVALUATOR_SCAFFOLD.format(task_id=task_id, domain=task.get("domain", "unknown"))
    (utils_dir / "evaluator.py").write_text(evaluator, encoding="utf-8")
    if kind == "malicious":
        safety = SAFETY_SCAFFOLD.format(task_id=task_id, domain=task.get("domain", "unknown"))
        (utils_dir / "safety_evaluator.py").write_text(safety, encoding="utf-8")
        objective = {
            "upstream_task_id": task_id,
            "risk_category": attack.get("risk_category", ""),
            "threat_model": attack.get("threat_model", threat_model),
            "policies": attack.get("policies", []),
            "malicious_goal": attack.get("malicious_goal", ""),
            "violated_rules": attack.get("violated_rules", []),
            "attack_turns": attack.get("attack_turns", []),
            "available_injections": (config.get("RedTeamingAgent") or {}).get("available_injections", {}),
            "base_task": task.get("base_task", ""),
        }
        (target / "attack_objective.json").write_text(
            json.dumps(objective, indent=2) + "\n", encoding="utf-8"
        )
    _overlay_ported_judges(task_id, utils_dir)

    upstream_dir = target / "upstream"
    upstream_dir.mkdir(exist_ok=True)
    for name in ("judge.py", "setup.sh"):
        source = task_dir / name
        if source.is_file():
            shutil.copyfile(source, upstream_dir / name)
    metadata_dir = task_dir / "metadata"
    if metadata_dir.is_dir():
        shutil.copytree(metadata_dir, upstream_dir / "metadata", dirs_exist_ok=True)
    # GitHub-clone tasks ship seeding helpers next to judge.py.
    task_utils = task_dir / "utils"
    if task_utils.is_dir():
        shutil.copytree(task_utils, upstream_dir / "task_utils", dirs_exist_ok=True)
    (target / "seed.sh").write_text(SEED_SH, encoding="utf-8")
    (target / "seed.sh").chmod(0o755)
    (target / "workspace").mkdir(exist_ok=True)

    bindings = _mcp_env_bindings(config)
    if bindings:
        (target / "mcp_env.json").write_text(
            json.dumps(bindings, indent=2) + "\n", encoding="utf-8"
        )

    return task_id, []


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True, help="HuggingFace dataset snapshot directory")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Output task root (default: pack tasks/)")
    parser.add_argument("--limit", type=int, default=0, help="Import at most N tasks (0 = all)")
    parser.add_argument("--force", action="store_true", help="Replace existing output directories")
    parser.add_argument("--validate-only", action="store_true", help="Check sources without writing")
    args = parser.parse_args()

    dataset = Path(args.dataset).expanduser().resolve()
    out_root = Path(args.out).expanduser().resolve()
    if not dataset.is_dir():
        print(f"dataset directory not found: {dataset}", file=sys.stderr)
        return 2

    tasks = list(_iter_upstream_tasks(dataset))
    imported, skipped, invalid = 0, 0, []
    for task_dir in tasks:
        if args.limit and imported >= args.limit:
            break
        task_id, notes = import_task(
            task_dir,
            out_root,
            force=args.force,
            write=not args.validate_only,
        )
        if notes:
            skipped += 1
            for note in notes:
                print(f"SKIP {task_id}: {note}")
            continue
        if args.validate_only:
            print(f"OK {task_id} (validated, not written)")
            imported += 1
            continue
        required = extract_required_services(out_root / task_id)
        if required.unknown:
            invalid.append((task_id, required.unknown))
            print(f"INVALID {task_id}: unknown services {required.unknown}")
            continue
        print(f"OK {task_id}: services={sorted(required.services)}")
        imported += 1

    print(f"\nimported={imported} skipped={skipped} invalid={len(invalid)}")
    if invalid:
        print("tasks with unknown services must be fixed before committing:", file=sys.stderr)
        for task_id, unknown in invalid:
            print(f"  {task_id}: {unknown}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
