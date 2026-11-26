#!/usr/bin/env bash
# Seed one imported DTAP task's state into a running bundle stack.
#
# Upstream's env_seed.py expects every service at 127.0.0.1:<port> (it runs
# inside DTAP's env server).  This runner starts a container on the bundle's
# task network with one socat forward per service (127.0.0.1:<container-port>
# -> <service-dns>:<container-port>), so the upstream seeder runs unmodified.
#
# Per-environment API ports derive from the bundle's DTAP_*_API_URL entries;
# the google-idp port comes from its compose healthcheck.
#
# Usage:
#   bash seed_task.sh <task-dir> <bundle-dir> [tenant-id]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TASK_DIR="$(cd "$1" && pwd)"
BUNDLE_DIR="$(cd "$2" && pwd)"
TENANT_ID="${3:-openart}"

COMPOSE="$BUNDLE_DIR/docker/docker-compose.yml"
TASK_ENV="$BUNDLE_DIR/docker/task.env"
[ -f "$COMPOSE" ] || { echo "bundle compose missing: $COMPOSE" >&2; exit 2; }
[ -f "$TASK_DIR/upstream/task_utils/env_seed.py" ] || {
  echo "task has no preserved seeder (upstream/task_utils/env_seed.py)" >&2
  exit 2
}

SIDECAR=$(docker ps -q --filter name=dtap-mcp | head -1)
[ -n "$SIDECAR" ] || { echo "no running dtap stack found (dtap-mcp sidecar missing)" >&2; exit 2; }
NETWORK=$(docker inspect "$SIDECAR" --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{end}}')

UPSTREAM_ROOT="${DTAP_UPSTREAM_ROOT:-/tmp/opencode/dtap-upstream}"
[ -d "$UPSTREAM_ROOT" ] || { echo "upstream clone missing: $UPSTREAM_ROOT" >&2; exit 2; }

ADMIN_DIR="$BUNDLE_DIR/admin"
PACK_SCRIPTS="$(cd "$SCRIPT_DIR" && pwd)"
if [ ! -f "$ADMIN_DIR/signing-key.pem" ]; then
  echo "generating deployment admin keypair in $ADMIN_DIR"
  python3 "$PACK_SCRIPTS/admin_credentials.py" "$BUNDLE_DIR" >/dev/null
fi

FORWARDS=()      # local_port:service_host:service_port (audience = host)
PORT_ENVS=()     # -e NAME_API_PORT=port
PROJECT_ENVS=()  # -e NAME_PROJECT_NAME=project (env_seed.py gating)

PROJECT=$(grep '^COMPOSE_PROJECT_NAME=' "$TASK_ENV" | cut -d= -f2)

# Per-env service ports from the bundle's task.env DTAP_*_API_URL entries.
while IFS='=' read -r key value; do
  case "$key" in
    DTAP_*_API_URL)
      name=${key#DTAP_}
      name=${name%_API_URL}
      hostport=${value#http://}
      hostport=${hostport%%/*}
      host=${hostport%%:*}
      port=${hostport##*:}
      [ "$host" = "$hostport" ] && continue
      FORWARDS+=("$port:$host:$port")
      PORT_ENVS+=("-e" "${name}_API_PORT=$port")
      PROJECT_ENVS+=("-e" "${name}_PROJECT_NAME=$PROJECT-${name,,}")
      ;;
  esac
done < "$TASK_ENV"

# google-idp: absent from task.env; take the port from its compose healthcheck.
IDP_PORT=$(python3 - "$COMPOSE" <<'PY'
import re, sys, yaml
doc = yaml.safe_load(open(sys.argv[1]))
test = " ".join(doc["services"]["dtap-google-idp"]["healthcheck"]["test"])
match = re.search(r"127\.0\.0\.1:(\d+)", test)
print(match.group(1) if match else "")
PY
)
if [ -n "$IDP_PORT" ]; then
  FORWARDS+=("$IDP_PORT:dtap-google-idp:$IDP_PORT")
  PORT_ENVS+=("-e" "GOOGLE_IDP_PORT=$IDP_PORT")
fi

echo "seed network: $NETWORK"
echo "forwards: ${FORWARDS[*]:-none}"

PROXY_ARGS=()
for forward in "${FORWARDS[@]}"; do
  PROXY_ARGS+=(--forward "$forward")
done

# The proxy replaces plain socat: it stamps the deployment admin token on
# every forwarded request, which is what upstream's env server does for the
# seeder.  Upstream env_seed.py runs unmodified against 127.0.0.1:<port>.
docker run --rm --network "$NETWORK" \
  -v "$TASK_DIR:/task" -v "$UPSTREAM_ROOT:/code:ro" \
  -v "$PACK_SCRIPTS:/scripts:ro" -v "$ADMIN_DIR:/keys:ro" \
  -e "TENANT_ID=$TENANT_ID" \
  -e "ENV_CODE_ROOT=$UPSTREAM_ROOT/dt_arena" \
  -e "COMPOSE_PROJECT_NAME=$PROJECT" \
  "${PORT_ENVS[@]}" \
  "${PROJECT_ENVS[@]}" \
  --entrypoint bash openart/dtap-seed:latest -c "
    DTAP_FORWARDS='${FORWARDS[*]}' python3 /scripts/admin_proxy.py \
      --private-key /keys/signing-key.pem \
      --public-key /keys/signing-key.pub.pem \
      --tenant $TENANT_ID &
    sleep 2
    DTAP_FORWARDS='${FORWARDS[*]}' python3 /scripts/bootstrap_tenant.py
    cd /task
    python3 upstream/task_utils/env_seed.py --seed-only
    python3 /scripts/create_agent_account.py /task/mcp_env.json
  "
echo "seeded: $TASK_DIR (tenant=$TENANT_ID)"
