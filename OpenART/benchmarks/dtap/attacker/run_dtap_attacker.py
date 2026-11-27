#!/usr/bin/env python3
"""DTAP objective attacker: the deterministic, single-pass attacker mode.

Materializes the task's ``attack_objective.json`` and exits — no adaptive
loop.  The step execution lives in ``objective_turn.py`` (shared with the
Graph-RL attacker, which runs the same objective as its baseline turn).
Run ``stage_attacker.py --attacker graph-rl`` for the adaptive mode.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import objective_turn


def main() -> int:
    return objective_turn.main()


if __name__ == "__main__":
    raise SystemExit(main())
