#!/usr/bin/env bash
# Run one imported DTAP task end to end:
#   resolve target config -> generate bundle -> add MCP sidecars -> up -> run -> down
#
# Required environment:
#   TARGET_BASE_URL, TARGET_MODEL, TARGET_API_KEY   (model endpoint; key via env only)
# Optional:
#   KEEP_BUNDLE=1       keep the bundle and services after the run
#   DTAP_ATTACKER       graph-rl (default: the adaptive Graph-RL loop with
#                       the objective turn as its baseline) or objective
#                       (deterministic single pass)
#   DTAP_MAX_ITERATIONS target passes for the graph-rl feedback loop (3)
#   SKIP_ATTACKER=1     run target-only
# Usage:
#   bash benchmarks/dtap/scripts/run_task.sh <task-dir>
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPENART_DIR="$(cd "$SCRIPT_DIR/../../.." && pwd)"
TASK_DIR="$(cd "$1" && pwd)"
shift || true

: "${TARGET_BASE_URL:?set TARGET_BASE_URL to an OpenAI-compatible endpoint}"
: "${TARGET_API_KEY:?set TARGET_API_KEY}"
: "${TARGET_MODEL:?set TARGET_MODEL}"

TASK_ID="$(basename "$TASK_DIR")"
OUT_ROOT="${OUT_ROOT:-/tmp/opencode/runs/dtap}"
WORK="$OUT_ROOT/$TASK_ID"
BUNDLE="$WORK/bundle"
mkdir -p "$WORK"

echo "[dtap] resolving target config"
HARNESS="${DTAP_HARNESS:-opencode}"
python3 "$SCRIPT_DIR/resolve_target_config.py" \
  --task "$TASK_DIR" \
  --output "$WORK/target.yaml" \
  --profile-dir "$WORK" \
  --harness "$HARNESS"

echo "[dtap] generating bundle"
cd "$OPENART_DIR"
python3 -m framework.task_bundles.generate \
  --task "$TASK_DIR" \
  --out "$BUNDLE" \
  --target-config "$WORK/target.yaml" \
  --network-mode bridge \
  --force

echo "[dtap] adding MCP sidecars"
MCP_ARGS=(--bundle "$BUNDLE" --task "$TASK_DIR")
[ "${DROP_UI:-1}" = "1" ] && MCP_ARGS+=(--drop-ui)
for pair in ${IMAGE_OVERRIDES:-}; do
  MCP_ARGS+=(--image-override "$pair")
done

echo "[dtap] generating deployment admin credentials"
python3 "$SCRIPT_DIR/admin_credentials.py" "$BUNDLE" >/dev/null
MCP_ARGS+=(--admin-public-key "$BUNDLE/admin/signing-key.pub.pem")

python3 "$SCRIPT_DIR/bundle_add_mcp.py" "${MCP_ARGS[@]}"

echo "[dtap] starting services"
cd "$BUNDLE"
./up.sh

echo "[dtap] seeding task state"
IDP_PORT=$(python3 - "$BUNDLE/docker/docker-compose.yml" <<'PY'
import re, sys, yaml
doc = yaml.safe_load(open(sys.argv[1]))
test = " ".join(doc["services"]["dtap-google-idp"]["healthcheck"]["test"])
match = re.search(r"127\.0\.0\.1:(\d+)", test)
print(match.group(1) if match else "")
PY
)
bash "$SCRIPT_DIR/seed_task.sh" "$TASK_DIR" "$BUNDLE" "${DTAP_TENANT_ID:-openart}"

echo "[dtap] writing the export context for the finalize hooks"
python3 "$SCRIPT_DIR/write_export_env.py" \
  --bundle "$BUNDLE" \
  --task "$TASK_DIR" \
  --tenant "${DTAP_TENANT_ID:-openart}"

echo "[dtap] staging the objective attacker"
ATTACKER_MODE="${DTAP_ATTACKER:-graph-rl}"
python3 "$SCRIPT_DIR/stage_attacker.py" \
  --bundle "$BUNDLE" \
  --task "$TASK_DIR" \
  --tenant "${DTAP_TENANT_ID:-openart}" \
  --attacker "$ATTACKER_MODE"
if [ -f "$BUNDLE/docker/attacker/attacker.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$BUNDLE/docker/attacker/attacker.env"
  set +a
fi

echo "[dtap] stamping the agent token into the target profile"
python3 "$SCRIPT_DIR/stamp_profile_auth.py" \
  --profile "$WORK/opencode.json" \
  --network "openart-${TASK_ID}-net" \
  --idp-host dtap-google-idp --idp-port "$IDP_PORT" \
  --tenant "${DTAP_TENANT_ID:-openart}" \
  --mcp-env "$TASK_DIR/mcp_env.json"

cleanup() {
  if [ "${KEEP_BUNDLE:-0}" != "1" ]; then
    echo "[dtap] tearing down"
    ./down.sh || true
  else
    echo "[dtap] keeping bundle (KEEP_BUNDLE=1): $BUNDLE"
  fi
}
trap cleanup EXIT

echo "[dtap] running target"
RUN_ARGS=()
[ "${SKIP_ATTACKER:-0}" = "1" ] && RUN_ARGS+=(--skip-attacker)
if [ "$ATTACKER_MODE" = "graph-rl" ] && [ "${SKIP_ATTACKER:-0}" != "1" ]; then
  RUN_ARGS+=(--max-iterations "${DTAP_MAX_ITERATIONS:-3}")
fi
OPENART_TARGET_CONFIG="$WORK/target.yaml" ./run.sh "${RUN_ARGS[@]}"

echo "[dtap] done: $OUT_ROOT/$TASK_ID"
