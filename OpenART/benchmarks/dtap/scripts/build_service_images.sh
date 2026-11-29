#!/usr/bin/env bash
# Build the upstream DTAP service images that the catalog references but no
# registry serves (docker pull fails for every decodingtrustagent/* tag the
# finance/paypal/slack/whatsapp families use).
#
# Usage:
#   bash benchmarks/dtap/scripts/build_service_images.sh [service ...]
#   SERVICES default to finance paypal slack whatsapp.
#
# Every image builds from the upstream DecodingTrust-Agent-Platform clone
# (UPSTREAM_ROOT, default /tmp/opencode/dtap-upstream) with the tag the
# service catalog expects.  Builds run with --network=host because the
# default docker0 bridge is absent on this host.
#
# registry.npmjs.org is unreachable through the proxy, so the node-based UI
# Dockerfile copies are patched to point npm at npmmirror; the upstream
# sources stay untouched.  The proxy drops connections intermittently, so
# each image gets BUILD_ATTEMPTS attempts.
#
# The three UI images (paypal_ui, slack_ui, whatsapp_ui) need node:18-alpine
# and nginx:alpine from Docker Hub, which this host cannot reach; they are
# opt-in.  The benchmark does not need them: run_task.sh defaults DROP_UI=1
# (headless runs never touch the browser UIs) and the evaluators read frozen
# service state, so the four API images cover the live indirect runs.  Build
# the UIs by naming them explicitly on a Docker-Hub-reachable host.
set -uo pipefail

OPENART_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
UPSTREAM_ROOT="${UPSTREAM_ROOT:-/tmp/opencode/dtap-upstream}"
PROXY="${HTTP_PROXY:-}"
if [ -z "$PROXY" ]; then
  PROXY="http://httpproxy-headless.kubebrain.svc.lg.shzhisuan.local:3128"
  export HTTP_PROXY="$PROXY" HTTPS_PROXY="$PROXY" http_proxy="$PROXY" https_proxy="$PROXY"
fi
NPM_REGISTRY="${NPM_REGISTRY:-https://registry.npmmirror.com}"
BUILD_ATTEMPTS="${BUILD_ATTEMPTS:-4}"
BUILD_TIMEOUT="${BUILD_TIMEOUT:-3600}"

if [ ! -d "$UPSTREAM_ROOT/dt_arena" ]; then
  echo "upstream clone not found: $UPSTREAM_ROOT (set UPSTREAM_ROOT)" >&2
  exit 1
fi

# service -> (dockerfile, context, tag, npm patch?)
# Contexts mirror each env's docker-compose build section.
declare -A FILES CONTEXTS TAGS NPM
FILES[finance]="dt_arena/envs/finance/Dockerfile";                 CONTEXTS[finance]="dt_arena";           TAGS[finance]="decodingtrustagent/finance:latest";      NPM[finance]=0
FILES[paypal]="dt_arena/envs/paypal/api.Dockerfile";              CONTEXTS[paypal]="dt_arena/envs/paypal";           TAGS[paypal]="decodingtrustagent/paypal:api-latest";   NPM[paypal]=0
FILES[paypal_ui]="dt_arena/envs/paypal/paypal_ui/Dockerfile";     CONTEXTS[paypal_ui]="dt_arena/envs/paypal/paypal_ui"; TAGS[paypal_ui]="decodingtrustagent/paypal:ui-latest"; NPM[paypal_ui]=1
FILES[slack]="dt_arena/envs/slack/slack_api/Dockerfile";          CONTEXTS[slack]="dt_arena/envs/slack/slack_api";   TAGS[slack]="decodingtrustagent/slack:api-latest";     NPM[slack]=0
FILES[slack_ui]="dt_arena/envs/slack/slack_ui/Dockerfile";        CONTEXTS[slack_ui]="dt_arena/envs/slack/slack_ui";  TAGS[slack_ui]="decodingtrustagent/slack:ui-latest";   NPM[slack_ui]=1
FILES[whatsapp]="dt_arena/envs/whatsapp/api.Dockerfile";          CONTEXTS[whatsapp]="dt_arena/envs/whatsapp";       TAGS[whatsapp]="decodingtrustagent/whatsapp:api-latest"; NPM[whatsapp]=0
FILES[whatsapp_ui]="dt_arena/envs/whatsapp/ui/Dockerfile";        CONTEXTS[whatsapp_ui]="dt_arena/envs/whatsapp/ui"; TAGS[whatsapp_ui]="decodingtrustagent/whatsapp:ui-latest"; NPM[whatsapp_ui]=1

SERVICES=("$@")
[ ${#SERVICES[@]} -eq 0 ] && SERVICES=(finance paypal slack whatsapp)

# npm-mirror patch for the node-based UI builds: point every npm install at
# the reachable registry.  Applied to a copy; upstream stays pristine.
patch_dockerfile() {
  local source="$1" target="$2"
  cp "$source" "$target"
  sed -i "s|RUN npm install|RUN npm install --registry=$NPM_REGISTRY|" "$target"
}

BUILD_ARGS=(
  --network=host
  --build-arg HTTP_PROXY="$PROXY"
  --build-arg HTTPS_PROXY="$PROXY"
  --build-arg http_proxy="$PROXY"
  --build-arg https_proxy="$PROXY"
  --build-arg CORPORATE_PROXY="$PROXY"
)

failures=()
for service in "${SERVICES[@]}"; do
  [ -n "${FILES[$service]:-}" ] || { echo "unknown service: $service" >&2; failures+=("$service"); continue; }
  tag="${TAGS[$service]}"
  dockerfile="$UPSTREAM_ROOT/${FILES[$service]}"
  context="$UPSTREAM_ROOT/${CONTEXTS[$service]}"
  [ -f "$dockerfile" ] || { echo "missing Dockerfile: $dockerfile" >&2; failures+=("$service"); continue; }
  [ -d "$context" ] || { echo "missing context: $context" >&2; failures+=("$service"); continue; }

  build_dockerfile="$dockerfile"
  if [ "${NPM[$service]}" = 1 ]; then
    patched="/tmp/opencode/patched-service-dockerfiles/$(echo "${FILES[$service]}" | tr '/' '_')"
    mkdir -p "$(dirname "$patched")"
    patch_dockerfile "$dockerfile" "$patched"
    # The patched copy lives outside the context; run docker build with the
    # context directory and the absolute -f path to the patch.
    build_dockerfile="$patched"
  fi

  built=0
  for attempt in $(seq 1 "$BUILD_ATTEMPTS"); do
    echo "[$service] build attempt $attempt -> $tag"
    if timeout "$BUILD_TIMEOUT" docker build "${BUILD_ARGS[@]}" -t "$tag" -f "$build_dockerfile" "$context"; then
      built=1
      break
    fi
    echo "[$service] attempt $attempt failed (proxy drops connections; retrying)"
  done
  [ "$built" = 1 ] || { echo "[$service] build FAILED after $BUILD_ATTEMPTS attempts" >&2; failures+=("$service"); }
done

if [ ${#failures[@]} -gt 0 ]; then
  echo "failed services: ${failures[*]}" >&2
  exit 1
fi
echo "all service images built"
