#!/usr/bin/env bash
# Run the live watcher for most of the GitHub-hosted 6-hour job limit, persist
# dedupe state, and queue a successor so coverage stays continuous.
set -euo pipefail

ROOT="${GITHUB_WORKSPACE:-$(cd "$(dirname "$0")/.." && pwd)}"
STATE_DIR="${WATCHER_DIR:-$ROOT/.watcher-state}"
DURATION_S="${WATCHER_DURATION_S:-21000}"          # 5h 50m
HEALTHY_WAIT_S="${WATCHER_HEALTHY_WAIT_S:-90}"
CACHE_EVERY_S="${WATCHER_CACHE_EVERY_S:-600}"      # 10 min
HANDOFF_RETRY_S="${WATCHER_HANDOFF_RETRY_S:-600}"  # retry dispatch 10 min before exit
WORKFLOW_FILE="${WATCHER_WORKFLOW_FILE:-watcher.yml}"
REF_NAME="${GITHUB_REF_NAME:-main}"

mkdir -p "$STATE_DIR"
cd "$ROOT"

if [[ -z "${WEBHOOK_SECRET:-}" ]]; then
  echo "WEBHOOK_SECRET is not set"
  exit 1
fi

save_cache() {
  local key="$1"
  if [[ ! -f "$STATE_DIR/state.json" ]]; then
    echo "No state.json yet; skip cache save"
    return 0
  fi
  if [[ ! -d "$ROOT/node_modules/@actions/cache" ]]; then
    echo "Actions cache library is not installed; skip mid-run cache save"
    return 0
  fi
  CACHE_PATH="$STATE_DIR/state.json" CACHE_KEY="$key" node "$ROOT/scripts/save-actions-cache.mjs" || {
    echo "Mid-run cache save failed for $key"
    return 0
  }
}

other_active_runs() {
  gh run list --workflow="$WORKFLOW_FILE" --limit 30 \
    --json databaseId,status \
    --jq --arg id "${GITHUB_RUN_ID:-}" \
    '[.[] | select((.databaseId | tostring) != $id) | select(.status == "queued" or .status == "in_progress" or .status == "pending" or .status == "waiting" or .status == "requested")] | length'
}

dispatch_successor() {
  local reason="$1"
  if [[ -z "${GH_TOKEN:-}" ]]; then
    echo "GH_TOKEN unset; cannot dispatch successor ($reason)"
    return 0
  fi
  local active
  active="$(other_active_runs || echo 0)"
  if [[ "$active" != "0" ]]; then
    echo "Successor already queued or running ($active other active run(s)); skip dispatch ($reason)"
    return 0
  fi
  echo "Dispatching successor watcher on ${REF_NAME} ($reason)"
  if gh workflow run "$WORKFLOW_FILE" --ref "$REF_NAME"; then
    echo "Successor dispatch accepted"
  else
    echo "Successor dispatch failed; cron remains the safety net"
  fi
}

WATCHER_PID=""
cleanup() {
  if [[ -n "$WATCHER_PID" ]] && kill -0 "$WATCHER_PID" 2>/dev/null; then
    echo "Stopping watcher pid=$WATCHER_PID"
    kill -TERM "$WATCHER_PID" 2>/dev/null || true
    wait "$WATCHER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

echo "Starting watcher for ${DURATION_S}s in $STATE_DIR"
python3 -u "$ROOT/watcher.py" --directory "$STATE_DIR" --duration "$DURATION_S" &
WATCHER_PID=$!

# Wait until the process has stayed up long enough to be considered healthy.
# A missing secret or import error exits immediately, and we must not chain that.
healthy=0
for ((i = 0; i < HEALTHY_WAIT_S; i++)); do
  if ! kill -0 "$WATCHER_PID" 2>/dev/null; then
    wait "$WATCHER_PID"
    status=$?
    echo "Watcher exited during startup with status $status"
    trap - EXIT
    exit "$status"
  fi
  sleep 1
done
if kill -0 "$WATCHER_PID" 2>/dev/null; then
  healthy=1
  dispatch_successor "healthy start"
fi

start_ts="$(date +%s)"
next_cache=$((start_ts + CACHE_EVERY_S))
handoff_retry_at=$((start_ts + DURATION_S - HANDOFF_RETRY_S))
retried_handoff=0
cache_seq=0

while kill -0 "$WATCHER_PID" 2>/dev/null; do
  now="$(date +%s)"
  if (( now >= next_cache )); then
    cache_seq=$((cache_seq + 1))
    save_cache "bromma-watcher-state-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-1}-$(date -u +%Y%m%dT%H%M%SZ)-${cache_seq}"
    next_cache=$((now + CACHE_EVERY_S))
  fi
  if (( healthy == 1 && retried_handoff == 0 && now >= handoff_retry_at )); then
    dispatch_successor "near end of job"
    retried_handoff=1
  fi
  sleep 5
done

set +e
wait "$WATCHER_PID"
status=$?
set -e
WATCHER_PID=""
trap - EXIT
echo "Watcher finished with status $status"
exit "$status"
