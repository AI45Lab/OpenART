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

Profiles for the remaining harnesses in `../targets.yaml` follow the
same pattern per their config formats.
