# Per-harness MCP profiles

`opencode.template.json` is **implemented**: the resolver
(`../scripts/resolve_target_config.py`) renders it per task with one
remote `dtap_<env>` server per environment, pointing at the
`dtap-mcp-<env>:9100/mcp` sidecars the bundle post-processor adds.

Upstream declares each task's environments with env-var configuration
(`Agent.mcp_servers` on the HuggingFace side, `Environment.resources` in
the GitHub clone); the importer preserves the auth env vars in
`mcp_env.json`, and the sidecars consume them.

Rendering rules:

- server names use underscores (`dtap_finance`) so OpenCode's
  `<server>_<tool>` naming matches the profile's `dtap_*` allow-rule;
- service endpoints and credentials come from the bundle's `task.env`
  and `mcp_env.json`, never hard-coded;
- the attacker gets no profile write access; `check_target_config.py`
  re-asserts the rendered config inside the target container and the run
  fails closed on drift.

Every other harness in `../targets.yaml` renders through the same
resolver (`--harness <name>`): each harness's profile is built from its
model template in `configs/target-model-json/` with the servers injected
in its native format (`mcp_servers` TOML for codex, `httpUrl` for gemini,
`mcpServers` for the claude-style add-mode files, nested `mcp` blocks for
the opencode family, `extensions` for goose, ...).  Only opencode has run
live so far; the others need their runner images.
