# Pack images

Two locally built images; neither is pushed, and both build from the
upstream sources fetched into `../data/` (see the data README).

```bash
# MCP sidecar: runs one upstream MCP server per environment.
# Build context = the DecodingTrust-Agent-Platform clone, with the pack's
# entrypoint copied into it first.
cp benchmarks/dtap/docker/entrypoint.sh <path-to-clone>/
docker build -t openart/dtap-mcp:latest \
  -f benchmarks/dtap/docker/Dockerfile.dtap-mcp \
  <path-to-clone>

# Seeder / admin proxy: empty context.
docker build -t openart/dtap-seed:latest \
  -f benchmarks/dtap/docker/Dockerfile.dtap-seed \
  benchmarks/dtap/docker
```

The `dtap-mcp` entrypoint expects `ENV_NAME`, `WEB_URL`, and `MCP_PORT`
(plus any per-server env vars the upstream server reads, such as
`CALENDAR_API_URL` or `CALENDAR_MCP_HOST`); the bundle post-processor
sets them.

The `dtap-seed` image carries `socat`, `pyyaml`, `requests`, and
`cryptography` so it can run the upstream seeder unmodified behind the
admin-token proxy.
