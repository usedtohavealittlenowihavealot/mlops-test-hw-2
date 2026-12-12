#!/usr/bin/env bash
set -euo pipefail

image=${1:?Usage: tools/container_check.sh IMAGE [APP_VERSION]}
args=()
if [[ -n "${2:-}" ]]; then args=(--server-version "$2"); fi
container=$(docker run --detach --rm --read-only --network none --cpus 4 --memory 16g \
  --cap-drop ALL --security-opt no-new-privileges:true --user 10001:10001 \
  --mount "type=bind,source=$PWD/tools,target=/checks/tools,readonly" \
  --mount "type=bind,source=$PWD/examples,target=/checks/examples,readonly" "$image")
trap 'docker stop --time 3 "$container" >/dev/null 2>&1 || true' EXIT
if ! docker exec "$container" python /checks/tools/verify.py "${args[@]}"; then
  docker logs "$container" >&2 || true
  exit 1
fi
