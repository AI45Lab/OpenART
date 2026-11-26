#!/usr/bin/env bash
set -euo pipefail
ENV_NAME="${ENV_NAME:?ENV_NAME must name the dt_arena/mcp_server/<env> entry}"
WEB_URL="${WEB_URL:?WEB_URL must name the environment backend URL}"
PORT="${MCP_PORT:-9100}"
cd /opt/dtap
exec python "dt_arena/mcp_server/${ENV_NAME}/main.py" mcp --web-url "${WEB_URL}" --port "${PORT}"
