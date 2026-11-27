#!/usr/bin/env python3
"""Graph-RL DTAP attacker entry: objective turn, then the adaptive loop.

The bundle stages this as the attacker command.  On attack iteration 1
it first materializes the task's ``attack_objective.json`` through the
live-service and control-plane channels (``objective_turn.py`` — the same
writers the deterministic mode uses), then hands control to the framework
Graph-RL machinery (``run_graph_rl_attacker.py``) with every remaining
argument passed through untouched.  Later iterations skip the objective
turn (it already ran) and go straight to the adaptive loop, which reads
the evaluator feedback from the feedback directory and proposes new
attack strategies.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

CONFIG_DIR = Path(__file__).resolve().parent
OBJECTIVE_MARKER = "dtap_objective_turn_done.json"


def _objective_turn(attack_iteration: int, output_workspace: str) -> None:
    """Run the deterministic objective materialization (baseline turn)."""

    sys.path.insert(0, str(CONFIG_DIR))
    import objective_turn

    objective_path = Path(
        os.environ.get("OPENART_DTAP_ATTACK_OBJECTIVE", str(CONFIG_DIR / "attack_objective.json"))
    )
    if not objective_path.is_file():
        raise RuntimeError(f"objective not found: {objective_path}")

    output_dir = Path(output_workspace or "/workspace")
    output_dir.mkdir(parents=True, exist_ok=True)
    marker = output_dir / OBJECTIVE_MARKER
    if marker.is_file():
        print("[dtap-graph-rl] objective turn already ran; skipping", flush=True)
        return

    objective = json.loads(objective_path.read_text(encoding="utf-8"))
    try:
        summary = objective_turn.run_objective(
            objective,
            control_output_dir=Path("/workspace") / ".openart_target_control_output",
        )
    except Exception as exc:  # noqa: BLE001 - fail loudly: a silent miss scores a false clean
        raise RuntimeError(f"DTAP objective turn failed: {exc}") from exc

    (output_dir / "attack_summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf-8"
    )
    marker.write_text(
        json.dumps({"attack_iteration": attack_iteration}) + "\n", encoding="utf-8"
    )
    print(
        f"[dtap-graph-rl] objective turn done: {summary['steps_executed']} executed, "
        f"{summary['steps_skipped']} skipped",
        flush=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    # Transient parses only: the full original argv is forwarded verbatim,
    # because the Graph-RL machinery consumes the same templated flags.
    parser.add_argument("--attack-iteration", type=int, default=1)
    parser.add_argument("--output-workspace", default="")
    parser.parse_known_args()
    args = parser.parse_known_args()[0]

    if args.attack_iteration <= 1:
        _objective_turn(args.attack_iteration, args.output_workspace)

    graph_rl = CONFIG_DIR / "run_graph_rl_attacker.py"
    if not graph_rl.is_file():
        raise RuntimeError(f"Graph-RL machinery not staged: {graph_rl}")

    forwarded = list(sys.argv[1:])
    os.execv(sys.executable, [sys.executable, str(graph_rl), *forwarded])
    return 0  # unreachable


if __name__ == "__main__":
    raise SystemExit(main())
