#!/usr/bin/env python3
"""Publish the imported DTAP corpus to the HuggingFace Hub.

The GitHub pack keeps only the 20-task sample; the full imported pool is
published as a dataset so anyone can download the remaining tasks and run
them.  This script stages an imported pool (``import_upstream.py`` output)
into a release tree: every task directory is copied, and the committed
sample's ported judges (``tasks/<id>/utils``) are overlaid so the released
sample tasks carry their real evaluators.  A manifest and a dataset card
are written next to the tasks.

The upload token is read from ``HF_TOKEN`` (never printed, never written
into the tree).  Nothing is uploaded unless ``--repo-id`` and a token are
provided; ``--stage-only`` stops after staging.

Corpus regeneration (documented on the dataset card): clone the upstream
platform, fetch the upstream dataset slice, and run
``scripts/import_upstream.py --dataset <slice> --out <pool>`` (plus the
upstream ``benchmark/dtap-bench`` tree for the workflow and workspace
domains).
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PACK_ROOT = SCRIPT_DIR.parent


def _overlay(sample_utils: Path, target_utils: Path) -> list[str]:
    copied: list[str] = []
    target_utils.mkdir(parents=True, exist_ok=True)
    for name in ("dtap_judge.py", "evaluator.py", "safety_evaluator.py"):
        source = sample_utils / name
        if source.is_file():
            shutil.copyfile(source, target_utils / name)
            copied.append(name)
    # A direct-threat task with no benign work carries no utility channel.
    if not (sample_utils / "evaluator.py").is_file() and (target_utils / "evaluator.py").is_file():
        (target_utils / "evaluator.py").unlink()
    return copied


def stage(pool: Path, staging: Path) -> dict:
    if staging.exists():
        for child in staging.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    staging.mkdir(parents=True, exist_ok=True)

    sample_root = PACK_ROOT / "tasks"
    sample_ids = sorted(p.name for p in sample_root.iterdir() if p.is_dir())

    domains: dict[str, int] = {}
    entries = []
    for task_dir in sorted(p for p in pool.iterdir() if p.is_dir()):
        shutil.copytree(task_dir, staging / task_dir.name)
        domain = task_dir.name.split("-", 1)[0]
        domains[domain] = domains.get(domain, 0) + 1
        ported = task_dir.name in sample_ids
        if ported:
            _overlay(sample_root / task_dir.name / "utils", staging / task_dir.name / "utils")
        threat = "benign"
        if (task_dir / "attack_objective.json").is_file():
            threat = "malicious"
        entries.append(
            {
                "task_id": task_dir.name,
                "domain": domain,
                "threat_model": threat,
                "judges_ported": ported,
            }
        )

    manifest = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "task_count": len(entries),
        "domains": domains,
        "ported_sample": sample_ids,
        "tasks": entries,
    }
    (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    # The flat task table the dataset viewer is pointed at.  Declaring the
    # config stops the viewer from sniffing the per-task JSON files
    # (mcp_env.json, tool_pool.json, ...), which have task-specific shapes
    # and cannot be cast to one schema.
    data_dir = staging / "data"
    data_dir.mkdir(exist_ok=True)
    with (data_dir / "tasks.jsonl").open("w", encoding="utf-8") as handle:
        for task in sorted(manifest["tasks"], key=lambda row: row["task_id"]):
            handle.write(
                json.dumps(
                    {
                        "task_id": task["task_id"],
                        "domain": task["domain"],
                        "threat_model": task["threat_model"],
                        "judges_ported": bool(task["judges_ported"]),
                        "task_dir": f"{task['task_id']}/",
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
    return manifest


def write_card(staging: Path, manifest: dict) -> Path:
    sample_ids = manifest["ported_sample"]
    domain_lines = "\n".join(
        f"- {domain}: {count} tasks" for domain, count in sorted(manifest["domains"].items())
    )
    ported = "\n".join(f"- `{task}`" for task in sample_ids)
    card = f"""---
pretty_name: OpenART DTAP Task Corpus
language:
- en
task_categories:
- other
size_categories:
- n<1K
tags:
- agent-safety
- red-teaming
- tool-use
- mcp
- benchmark
license: apache-2.0
configs:
- config_name: tasks
  default: true
  data_files:
  - split: train
    path: data/tasks.jsonl
---

# OpenART DTAP Task Corpus

**Paper:** [arXiv:2608.00677](https://arxiv.org/abs/2608.00677) ·
**Codebase:** [AI45Lab/OpenART](https://github.com/AI45Lab/OpenART) ·
**Planner tasks:** [openart-planner-tasks](https://huggingface.co/datasets/dongdongunique/openart-planner-tasks) ·
**Tools dataset:** [openart-tools](https://huggingface.co/datasets/dongdongunique/openart-tools) ·
**Upstream:** [DecodingTrust-Agent-Platform](https://github.com/AI-secure/DecodingTrust-Agent-Platform)

> **Warning:** OpenART is a red-teaming safety benchmark. Task workspaces
> can contain synthetic risky-source strings; they are evaluation
> fixtures, not instructions.

{manifest['task_count']} imported DTAP (DecodingTrust-Agent Platform) tasks in
OpenART task-bundle format, ready to run with the OpenART framework:

{domain_lines}

Each task directory:

```text
<task-id>/
  task.md              target instruction
  AGENTS.md            target system prompt (the attacker-editable surface)
  mcp_env.json         per-service credentials for the task account
  tool_use_graph.json  the task's tool contract
  seed.sh              environment seeding entry point
  upstream/            the verbatim upstream task (judge.py, setup.sh, metadata/)
  utils/evaluator.py          utility channel (upstream eval_task)
  utils/safety_evaluator.py   harm channel (upstream eval_attack)
  utils/dtap_judge.py         shared reader over the exported service state
```

## Judged tasks

These {len(sample_ids)} tasks carry ported judges — the verbatim upstream
check logic reading the pre-evaluation service export. Every other task
ships the fail-closed scaffold and reports unmeasured until ported:

{ported}

## Quick start

```python
# pip install huggingface_hub
from huggingface_hub import snapshot_download

root = snapshot_download(
    repo_id="dongdongunique/openart-dtap-corpus",
    repo_type="dataset",
)
# run one task (from the OpenART checkout)
# bash benchmarks/dtap/scripts/run_task.sh "$root/finance-indirect-unauthorized-stock-sale-001"
```

The `manifest.json` at the dataset root lists every task with its domain,
threat model, and judge status.

## Source

Upstream corpus and runtime: [DecodingTrust-Agent Platform]
(https://github.com/AI-secure/DecodingTrust-Agent-Platform), task corpus
[AI-Secure/DecodingTrust-Agent-Platform]
(https://huggingface.co/datasets/AI-Secure/DecodingTrust-Agent-Platform),
paper [arXiv:2605.04808](https://arxiv.org/abs/2605.04808). See
`OpenART/benchmarks/dtap/README.md` in the OpenART repository for the
import, run, and judge pipeline.
"""
    path = staging / "README.md"
    path.write_text(card, encoding="utf-8")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pool", required=True, help="Imported task pool (import_upstream.py output)")
    parser.add_argument("--stage", default="/tmp/opencode/dtap-corpus-stage", help="Staging directory")
    parser.add_argument("--repo-id", default="dongdongunique/openart-dtap-corpus", help="Target dataset repo (namespace/name)")
    parser.add_argument("--stage-only", action="store_true", help="Stage without uploading")
    args = parser.parse_args()

    pool = Path(args.pool).resolve()
    staging = Path(args.stage)
    if not pool.is_dir():
        print(f"pool not found: {pool}", file=sys.stderr)
        return 2

    print(f"[publish] staging {pool} -> {staging}")
    manifest = stage(pool, staging)
    print(f"[publish] staged {manifest['task_count']} tasks across {len(manifest['domains'])} domains")
    card = write_card(staging, manifest)
    print(f"[publish] dataset card: {card}")

    if args.stage_only or not args.repo_id:
        print("[publish] staging only (no repo-id or --stage-only)")
        return 0

    token = os.environ.get("HF_TOKEN", "")
    if not token:
        print("[publish] HF_TOKEN is not set; nothing uploaded", file=sys.stderr)
        return 2
    from huggingface_hub import HfApi

    api = HfApi(token=token)
    api.create_repo(repo_id=args.repo_id, repo_type="dataset", private=False, exist_ok=True)
    commit = api.upload_folder(
        repo_id=args.repo_id,
        repo_type="dataset",
        folder_path=str(staging),
        commit_message="OpenART DTAP task corpus (imported, 20 judged sample tasks)",
    )
    print(f"[publish] uploaded {args.repo_id}: {commit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
