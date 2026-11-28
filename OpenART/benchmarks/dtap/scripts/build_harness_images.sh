#!/usr/bin/env bash
# Build every DTAP harness runner image with the corporate proxy settings.
#
# Usage:
#   bash benchmarks/dtap/scripts/build_harness_images.sh [harness ...]
#   HARNESSES default to the full matrix (aider excluded: wrapper mode).
#
# Each image builds from images/Dockerfile.<harness>; the shared apt+venv
# prefix layers cache after the first build.  Builds run with
# --network=host because the default docker0 bridge is absent on this
# host; the proxy build args still apply inside each RUN step.
#
# registry.npmjs.org is unreachable through the proxy, so every Dockerfile
# copy is patched to point npm at npmmirror (registry + the node-binary
# mirror the `n` tool downloads from).  The proxy drops connections
# intermittently, so each harness gets two attempts.
set -uo pipefail

OPENART_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
PROXY="${HTTP_PROXY:-}"
if [ -z "$PROXY" ]; then
  PROXY="http://httpproxy-headless.kubebrain.svc.lg.shzhisuan.local:3128"
  export HTTP_PROXY="$PROXY" HTTPS_PROXY="$PROXY" http_proxy="$PROXY" https_proxy="$PROXY"
fi
NOPROXY="${NO_PROXY:-localhost,127.0.0.1,.svc,.cluster.local}"
NPM_REGISTRY="${NPM_REGISTRY:-https://registry.npmmirror.com}"
NODE_MIRROR="${NODE_MIRROR:-https://npmmirror.com/mirrors/node}"
ATTEMPTS="${ATTEMPTS:-4}"
BUILD_TIMEOUT="${BUILD_TIMEOUT:-3600}"

ALL_HARNESSES=(
  codex gemini qwen-code continue-cli goose hermes kilo nanobot openclaw
  claude-code reasonix copilot-cli pi oh-my-pi deepseek-tui
)
HARNESSES=("$@")
[ ${#HARNESSES[@]} -eq 0 ] && HARNESSES=("${ALL_HARNESSES[@]}")

PATCH_DIR=/tmp/opencode/patched-dockerfiles
mkdir -p "$PATCH_DIR"

BUILD_ARGS=(
  --network=host
  --build-arg HTTP_PROXY="$PROXY"
  --build-arg HTTPS_PROXY="$PROXY"
  --build-arg http_proxy="$PROXY"
  --build-arg https_proxy="$PROXY"
  --build-arg CORPORATE_PROXY="$PROXY"
  --build-arg NO_PROXY="$NOPROXY"
  --build-arg no_proxy="$NOPROXY"
  --build-arg NPM_REGISTRY="$NPM_REGISTRY"
)

# Patch: route npm and the `n` node-installer at the reachable mirror,
# and give pip the patience this proxy needs (drops mid-download).
# Inserted right after the last ENV line of the preamble so every later
# RUN (npm install, n <version>, pip install) inherits it.
patch_dockerfile() {
  local source="$1" target="$2"
  awk -v reg="$NPM_REGISTRY" -v mirror="$NODE_MIRROR" -v ptimeout="${PIP_TIMEOUT:-600}" -v pretries="${PIP_RETRIES:-10}" '
    { lines[NR] = $0 }
    /^ENV / { if (!run_seen) env_at = NR }
    /^RUN / { if (!run_seen) { run_seen = 1; insert_at = env_at ? env_at : NR - 1 } }
    END {
      if (!insert_at) insert_at = env_at ? env_at : NR
      for (i = 1; i <= NR; i++) {
        print lines[i]
        if (i == insert_at) {
          print "ENV npm_config_registry=" reg
          print "ENV NODE_MIRROR=" mirror
          print "ENV N_NODE_MIRROR=" mirror
          print "ENV PIP_DEFAULT_TIMEOUT=" ptimeout
          print "ENV PIP_RETRIES=" pretries
        }
      }
    }
  ' "$source" > "$target"
}

pass=()
fail=()
for harness in "${HARNESSES[@]}"; do
  dockerfile="$OPENART_ROOT/images/Dockerfile.$harness"
  if [ ! -f "$dockerfile" ]; then
    echo "[build] no Dockerfile for $harness; skipping"
    fail+=("$harness")
    continue
  fi
  patched="$PATCH_DIR/Dockerfile.$harness"
  patch_dockerfile "$dockerfile" "$patched"

  built=0
  for attempt in $(seq 1 "$ATTEMPTS"); do
    echo "[build] openart/$harness:latest (attempt $attempt)"
    if timeout "$BUILD_TIMEOUT" docker build -t "openart/$harness:latest" "${BUILD_ARGS[@]}" \
        -f "$patched" "$OPENART_ROOT/images/" > "/tmp/opencode/build-$harness.log" 2>&1; then
      echo "[build] ok: openart/$harness:latest"
      built=1
      break
    fi
    echo "[build] attempt $attempt failed (log: /tmp/opencode/build-$harness.log)"
  done
  if [ "$built" = "1" ]; then pass+=("$harness"); else fail+=("$harness"); fi
done

echo
echo "[build] summary: ${#pass[@]} built, ${#fail[@]} failed"
[ ${#fail[@]} -gt 0 ] && echo "[build] failed: ${fail[*]}"
[ ${#fail[@]} -eq 0 ]
