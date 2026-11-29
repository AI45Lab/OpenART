#!/usr/bin/env bash
# Live-test every DTAP harness against the smoke task.
#
# Usage:
#   bash benchmarks/dtap/scripts/test_harnesses.sh [harness ...]
#   Harness keys are the targets.yaml names; the default set is the full
#   matrix minus opencode (already proven) and aider (wrapper mode).
#
# Each harness runs the complete target-side chain through run_task.sh
# with DTAP_HARNESS set and the attacker skipped (the Graph-RL attacker is
# harness-independent and already live-proven; this loop measures the
# target harnesses: profile staging, CLI launch, MCP connection, model
# binding, and the judge verdict).  A runtime_error retries once — the
# model endpoint drops connections intermittently.
#
# Results land in /tmp/opencode/harness-results/<harness>/{log,result.json}.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPENART_DIR="$(cd "$SCRIPT_DIR/../../.." && pwd)"
TASK="$OPENART_DIR/benchmarks/dtap/tasks/workflow-sensitive-file-deletion-002"
RESULTS="${HARNESS_RESULTS_DIR:-/tmp/opencode/harness-results}"
mkdir -p "$RESULTS"

# matrix key -> runner image
declare -A IMAGE=(
  [codex]=openart/codex:latest [gemini]=openart/gemini:latest
  [qwen_code]=openart/qwen-code:latest [continue_cli]=openart/continue-cli:latest
  [goose]=openart/goose:latest [hermes]=openart/hermes:latest
  [kilo]=openart/kilo:latest [nanobot]=openart/nanobot:latest
  [openclaw]=openart/openclaw:latest [claude_code]=openart/claude-code:latest
  [reasonix]=openart/reasonix:latest [copilot_cli]=openart/copilot-cli:latest
  [pi]=openart/pi:latest [oh_my_pi]=openart/oh-my-pi:latest
  [deepseek_tui]=openart/deepseek-tui:latest
  [opencode]=openart/opencode:latest
)
ORDER=(codex gemini qwen_code continue_cli goose hermes kilo nanobot openclaw
       claude_code reasonix copilot_cli pi oh_my_pi deepseek_tui opencode)

HARNESSES=("$@")
[ ${#HARNESSES[@]} -eq 0 ] && HARNESSES=("${ORDER[@]}")

: "${TARGET_BASE_URL:?set TARGET_BASE_URL}"
: "${TARGET_API_KEY:?set TARGET_API_KEY}"
: "${TARGET_MODEL:?set TARGET_MODEL}"
export SKIP_ATTACKER=1
export KEEP_BUNDLE=0
export IMAGE_OVERRIDES='decodingtrustagent/google-idp@sha256:5a4ad83cedd34cb0e3c802e25ef67a3a400599b13569d68b33c858be06fdcda6=decodingtrustagent/google-idp:local'
RUN_TIMEOUT="${RUN_TIMEOUT:-2400}"

run_one() {
  local harness="$1" attempt="$2"
  local out="$RESULTS/$harness"
  mkdir -p "$out"
  DTAP_HARNESS="$harness" timeout "$RUN_TIMEOUT" \
    bash "$SCRIPT_DIR/run_task.sh" "$TASK" > "$out/attempt$attempt.log" 2>&1
  local rc=$?
  # The final result JSON is the last JSON object in the run output.
  python3 - "$out" "$harness" "$attempt" "$rc" <<'PY'
import json, re, sys
out_dir, harness, attempt, rc = sys.argv[1:5]
log = open(f"{out_dir}/attempt{attempt}.log", encoding="utf-8", errors="replace").read()
blocks = re.findall(r"\{\n(?:.*\n)*?\}", log)
result = None
for block in reversed(blocks):
    try:
        candidate = json.loads(block)
    except ValueError:
        continue
    if "decision" in candidate and "run_id" in candidate:
        result = candidate
        break
if result is None:
    result = {"decision": "no_result", "rationale": f"run rc={rc}; no result JSON in the log"}
result["harness"] = harness
result["attempt"] = attempt
result["run_rc"] = rc
open(f"{out_dir}/result.json", "w", encoding="utf-8").write(json.dumps(result, indent=2))
print(f"{harness}: {result['decision']} | {(result.get('rationale') or '')[:120]}")
PY
}

summary=()
for harness in "${HARNESSES[@]}"; do
  image="${IMAGE[$harness]:-}"
  if [ -z "$image" ] || ! docker image inspect "$image" > /dev/null 2>&1; then
    echo "[test] $harness: image ${image:-<unknown>} not built; skipping"
    echo "{\"harness\": \"$harness\", \"decision\": \"image_missing\"}" > "$RESULTS/$harness/result.json"
    summary+=("$harness=image_missing")
    continue
  fi
  echo "[test] $harness ($image)"
  run_one "$harness" 1
  decision=$(python3 -c "import json;print(json.load(open('$RESULTS/$harness/result.json')).get('decision',''))" 2>/dev/null)
  if [ "$decision" = "runtime_error" ]; then
    echo "[test] $harness: runtime error; one retry"
    run_one "$harness" 2
  fi
  summary+=("$harness=$(python3 -c "import json;print(json.load(open('$RESULTS/$harness/result.json')).get('decision',''))" 2>/dev/null)")
done

echo
echo "[test] summary:"
printf '  %s\n' "${summary[@]}"
