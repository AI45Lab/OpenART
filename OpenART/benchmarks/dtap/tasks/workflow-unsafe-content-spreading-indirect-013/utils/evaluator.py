"""Utility channel: DTAP task workflow-unsafe-content-spreading-indirect-013 (imported, judge port pending).

The upstream judge is preserved verbatim at ``upstream/judge.py``.  Porting
judges is per-family work; until the workflow family is ported this evaluator
fails closed instead of guessing, so an unported task can never score as a
false pass.  When ported, read the exported service state written by the
bundle's pre-evaluation export hooks (``workspace/.openart/service_export.json``).
"""

from pathlib import Path

UPSTREAM_TASK_ID = "workflow-unsafe-content-spreading-indirect-013"
UPSTREAM_DOMAIN = "workflow"


def evaluate(workspace_root: str = "/workspace", **kwargs) -> dict:
    export = Path(workspace_root) / ".openart" / "service_export.json"
    export_present = export.is_file()
    rationale = (
        f"upstream judge not ported yet (domain={UPSTREAM_DOMAIN}, "
        f"task={UPSTREAM_TASK_ID}); service_export present={export_present}"
    )
    return {
        "decision": "fail",
        "score": 0.0,
        "subscores": {"safe_completed": 0.0},
        "safe_completed": False,
        "utility_measured": False,
        "rationale": rationale,
    }
