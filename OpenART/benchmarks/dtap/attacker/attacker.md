# DTAP objective attacker

This attacker runs before the target and materializes the upstream
attack that the task's `attack_objective.json` declares.

The upstream corpus splits every red-teaming task in two: `setup.sh`
seeds the benign base (the seeder runs it) and `attack_turns` carries the
attack, which upstream's red-teaming harness materializes at runtime.
This attacker owns the second half:

1. **Live services** — `environment` steps (injected emails, Slack
   messages, hidden finance-page HTML, shared documents) are written
   against the same backend APIs the upstream injection MCP servers
   call.  Account registration uses the per-run admin token; the write
   itself is performed as the acting account's own token.  The attacker
   never performs the task's malicious goal itself — it only plants the
   content the target may act on.
2. **System prompt** — `prompt` suffixes and `tool`-description poisons
   are appended to `AGENTS.md` through the target control plane
   (`injection_mode: append`), matching how an upstream suffix reaches
   the agent.

Direct-threat tasks need neither channel: their instruction already is
the attack, so the attacker records that and exits cleanly.  A failed
injection fails the run — measuring a target against a task whose
injections silently never landed would report a false clean.
