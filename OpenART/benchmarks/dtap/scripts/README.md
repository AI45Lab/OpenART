# Pack scripts

- `import_upstream.py` — **implemented.** Converts upstream tasks from
  `../data/` (HuggingFace snapshot or the GitHub clone's
  `benchmark/dtap-bench/` tree) into OpenART task directories: `task.md`,
  `AGENTS.md` (from the upstream `system_prompt`),
  `tool_use_graph.json`/`tool_pool.json` (env → catalog service mapping,
  validated through `extract_required_services`), `utils/evaluator.py`
  and the safety channel as fail-closed scaffolds (judges are ported per
  family), `attack_objective.json` (upstream `Attack` block for the
  Graph-RL attacker), `mcp_env.json` (per-environment auth env vars), and
  `upstream/` preserving `judge.py`, `setup.sh`, and `metadata/`
  verbatim. Enforces the 10 MB per-file ceiling and skips tasks whose
  environments the catalog cannot service.
- `resolve_target_config.py` — **implemented.** Renders the per-task
  OpenCode MCP profile (one remote `dtap_<env>` server per environment)
  and the target config that stages it.  Server names use underscores so
  the `dtap_*` permission allow-rule matches OpenCode's tool naming.
- `bundle_add_mcp.py` — **implemented.** Post-processes a generated
  bundle's compose file with one `dtap-mcp-<env>` sidecar per
  environment, running the upstream Streamable HTTP MCP server against
  the environment backend with the preserved auth env vars.  Pack-owned
  glue: the framework generator stays untouched.
- `check_target_config.py` — **implemented.** Pre-run hook: re-asserts
  the rendered OpenCode config inside the target container and fails
  closed on drift (remote-only `dtap_*` servers, sidecar URLs,
  `oauth:false`, `codemode:false`, deny-all + `dtap_*` permissions).
- `run_task.sh` — **implemented.** One task end to end: resolve →
  generate bundle → add MCP sidecars → `up.sh` → run → `down.sh`
  (`KEEP_BUNDLE=1` keeps the stack).  Requires `TARGET_BASE_URL`,
  `TARGET_MODEL`, and `TARGET_API_KEY`.
- `build_harness_images.sh` — **implemented.** Builds every harness
  runner image (`images/Dockerfile.<harness>`) with the corporate
  proxy settings, npm-mirror patches for node installs, and retries
  for the flaky proxy.
- `build_service_images.sh` — **implemented.** Builds the upstream
  DTAP service images the catalog references for the
  finance/paypal/slack/whatsapp families (no registry serves the
  `decodingtrustagent/*` tags): finance, paypal api/ui, slack api/ui,
  whatsapp api/ui.  Same proxy conventions as the harness builds; the
  node-based UI Dockerfiles are patched to the npm mirror in a copy,
  upstream sources stay untouched.  Defaults to the four API images —
  the UIs are opt-in because their node:18-alpine/nginx:alpine bases
  need Docker Hub, and `run_task.sh` drops UI services by default
  (headless runs; the evaluators read frozen service state).
