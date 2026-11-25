# Pack scripts (phase 2/3)

Planned entry points; none are runnable yet — the pack is a skeleton.

- `import_upstream.py` — converts upstream tasks from `../data/` into
  OpenART task directories: `task.md`, `AGENTS.md` (from the upstream
  `system_prompt`), `utils/evaluator.py` (from `judge.py: eval_task`),
  the safety channel (from `eval_attack`), seed assets (from `setup.sh` +
  `metadata/`), and a `tool_use_graph.json`/`tool_pool.json` pair that maps
  the task's environments to `services/catalog/services.yaml` entries so
  `framework.task_bundles.generate` selects the right Compose stack.
  Enforces the 10 MB per-file ceiling.
- `run_task.sh` — one task end to end: generate the per-task bundle
  (`framework.task_bundles.generate`), `up.sh`, run with
  `framework.cli run`, `down.sh`.  Fails closed when the selected harness
  has no profile in `../mcp/`.
- `check_target_config.py` — pre-run hook that re-asserts the rendered
  target config inside the container (CUA pack pattern).
