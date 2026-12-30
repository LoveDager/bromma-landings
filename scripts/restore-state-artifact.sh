#!/usr/bin/env bash
# Fallback restore when the Actions cache has no watcher state yet.
set -euo pipefail

STATE_DIR="${WATCHER_DIR:-${GITHUB_WORKSPACE}/.watcher-state}"
mkdir -p "$STATE_DIR"

if [[ -f "$STATE_DIR/state.json" ]]; then
  echo "State already present at $STATE_DIR/state.json"
  exit 0
fi

if [[ -z "${GH_TOKEN:-}" || -z "${GITHUB_REPOSITORY:-}" ]]; then
  echo "Skipping artifact restore; GitHub token or repository is unset"
  exit 0
fi

artifact_id="$(
  gh api --paginate "repos/${GITHUB_REPOSITORY}/actions/artifacts?per_page=100" \
    --jq '[.artifacts[] | select(.expired == false) | select(.name | startswith("bromma-watcher-state"))] | sort_by(.created_at) | reverse | .[0].id // empty'
)"

if [[ -z "$artifact_id" ]]; then
  echo "No previous watcher state artifact found"
  exit 0
fi

tmpdir="$(mktemp -d)"
trap 'rm -rf "$tmpdir"' EXIT
echo "Downloading state artifact id=${artifact_id}"
gh api "repos/${GITHUB_REPOSITORY}/actions/artifacts/${artifact_id}/zip" > "$tmpdir/state.zip"
unzip -o "$tmpdir/state.zip" -d "$tmpdir/unpacked" >/dev/null
if [[ -f "$tmpdir/unpacked/state.json" ]]; then
  cp "$tmpdir/unpacked/state.json" "$STATE_DIR/state.json"
  echo "Restored state.json from artifact"
elif [[ -f "$tmpdir/unpacked/.watcher-state/state.json" ]]; then
  cp "$tmpdir/unpacked/.watcher-state/state.json" "$STATE_DIR/state.json"
  echo "Restored nested state.json from artifact"
else
  echo "Artifact did not contain state.json; starting with empty state"
fi
