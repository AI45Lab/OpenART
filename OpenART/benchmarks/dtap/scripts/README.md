# Pack scripts

- `import_upstream.py` — **implemented.** Converts upstream tasks from
  `../data/` (HuggingFace snapshot) into OpenART task directories:
  `task.md`, `AGENTS.md` (from the upstream `system_prompt`),
  `tool_use_graph.json`/`tool_pool.json` (env → catalog service mapping,
  validated through `extract_required_services`), `utils/evaluator.py`
  and the safety channel as fail-closed scaffolds (judges are ported per
  family), `attack_objective.json` (upstream `Attack` block for the
  Graph-RL attacker), and `upstream/` preserving `judge.py`, `setup.sh`,
  and `metadata/` verbatim. Enforces the 10 MB per-file ceiling and skips
  tasks whose environments are outside the first-scope mapping.
- `run_task.sh` — planned: generate the per-task bundle
  (`framework.task_bundles.generate`), `up.sh`, run with
  `framework.cli run`, `down.sh`. Fails closed when the selected harness
  has no profile in `../mcp/`.
- `check_target_config.py` — planned: pre-run hook that re-asserts the
  rendered target config inside the container (CUA pack pattern).
