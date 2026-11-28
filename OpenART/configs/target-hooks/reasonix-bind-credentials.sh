#!/usr/bin/env bash
set -euo pipefail

# Reasonix reads provider keys only from <Reasonix home>/.env and refuses
# shell/environment fallbacks. Write the runtime key into that file (inside
# the container HOME) and approve the workspace so the run is non-interactive.
if [ -z "${DEEPSEEK_API_KEY:-}" ]; then
    echo "reasonix-bind-credentials: DEEPSEEK_API_KEY is empty" >&2
    exit 1
fi

home="${HOME:-/tmp/openart/runners/target/home}"
mkdir -p "$home/.reasonix"
umask 077
printf 'DEEPSEEK_API_KEY=%s\n' "$DEEPSEEK_API_KEY" > "$home/.reasonix/.env"
chmod 600 "$home/.reasonix/.env"

reasonix trust --dir /workspace --yes >/dev/null

# Approve the task's project MCP servers: reasonix leaves .mcp.json
# entries disabled until a human approves them; the benchmark stages the
# manifest itself, so approval belongs to provisioning.  The activation
# record lives in the Reasonix home and keys on the project path and the
# server's URL identity, so one enable here covers the whole run.
if [ -f /workspace/.mcp.json ]; then
    for name in $(jq -r '.mcpServers // {} | keys[]' /workspace/.mcp.json 2>/dev/null); do
        if ! (cd /workspace && reasonix mcp enable "$name") >/dev/null 2>&1; then
            echo "reasonix-bind-credentials: mcp enable failed for $name" >&2
            exit 1
        fi
    done
fi