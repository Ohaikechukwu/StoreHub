#!/usr/bin/env bash
set -euo pipefail

# Intentionally host-operated: the edge agent only stages releases and never
# restarts containers or changes the active image on its own.
#
# Safety rails:
#   - the previous image digest/version is saved to state/previous-release.json
#     before any change, so a bad release can be reverted with --rollback;
#   - `docker compose up -d --wait` gates success on the API healthcheck
#     actually passing with the new image;
#   - if the health gate fails, the previous image is restored automatically.
script_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
release_file="$script_dir/state/pending-release.json"
environment_file="$script_dir/.env"
previous_file="$script_dir/state/previous-release.json"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-180}"

log() { echo "[apply-release] $*"; }

rollback_previous() {
  if [ ! -f "$previous_file" ]; then
    echo "No previous release recorded at $previous_file; cannot roll back." >&2
    exit 1
  fi
  readarray -t prev < <(python3 - "$previous_file" <<'PY'
import json, sys
with open(sys.argv[1], encoding="utf-8") as handle:
    release = json.load(handle)
print(release.get("image_ref", ""))
print(release.get("version", ""))
PY
)
  if [ -z "${prev[0]:-}" ]; then
    echo "Previous release file has no image_ref." >&2
    exit 1
  fi
  log "Rolling back to ${prev[1]}"
  python3 - "$environment_file" "${prev[0]}" "${prev[1]}" <<'PY'
import pathlib, sys
path = pathlib.Path(sys.argv[1])
values = {"STORE_IMAGE": sys.argv[2], "STORE_APP_VERSION": sys.argv[3]}
lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
remaining = [line for line in lines if not any(line.startswith(f"{key}=") for key in values)]
remaining.extend(f"{key}={value}" for key, value in values.items())
path.write_text("\n".join(remaining) + "\n", encoding="utf-8")
PY
  cd "$script_dir"
  docker compose --env-file .env up -d --no-build --wait api edge-agent
  log "Rollback complete: running ${prev[1]}"
  exit 0
}

if [ "${1:-}" = "--rollback" ]; then
  rollback_previous
fi

if [ ! -f "$release_file" ]; then
  echo "No staged release found at $release_file" >&2
  exit 1
fi

readarray -t release_values < <(python3 - "$release_file" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    release = json.load(handle)
image = str(release.get("image_ref", ""))
version = str(release.get("version", ""))
if "@sha256:" not in image or not version:
    raise SystemExit("staged release must contain an immutable image_ref and version")
print(image)
print(version)
PY
)

if [ "${#release_values[@]}" -ne 2 ]; then
  echo "Staged release is invalid" >&2
  exit 1
fi

cd "$script_dir"

# Record the currently running image before touching anything, so --rollback
# has a known-good target even if this run dies halfway.
current_image="$(docker compose --env-file .env images api --format json 2>/dev/null | python3 -c 'import json,sys; print(json.loads(sys.stdin.read() or "[]")[0].get("Image",""))' 2>/dev/null || true)"
current_version="$(grep -E '^STORE_APP_VERSION=' .env 2>/dev/null | cut -d= -f2- || true)"
if [ -n "$current_image" ]; then
  python3 - "$previous_file" "$current_image" "${current_version:-unknown}" <<'PY'
import json, pathlib, sys
path = pathlib.Path(sys.argv[1])
path.parent.mkdir(parents=True, exist_ok=True)
path.write_text(json.dumps({"image_ref": sys.argv[2], "version": sys.argv[3]}, indent=2), encoding="utf-8")
PY
  log "Saved previous image (${current_version:-unknown}) for rollback"
fi

python3 - "$environment_file" "${release_values[0]}" "${release_values[1]}" <<'PY'
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
values = {"STORE_IMAGE": sys.argv[2], "STORE_APP_VERSION": sys.argv[3]}
lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
remaining = [line for line in lines if not any(line.startswith(f"{key}=") for key in values)]
remaining.extend(f"{key}={value}" for key, value in values.items())
path.write_text("\n".join(remaining) + "\n", encoding="utf-8")
PY

log "Pulling and starting release ${release_values[1]}"
docker compose --env-file .env pull api edge-agent
# --wait blocks until the api healthcheck passes; a broken image fails here
# instead of silently leaving a dead store node.
if docker compose --env-file .env up -d --no-build --wait --wait-timeout "$HEALTH_TIMEOUT" api edge-agent; then
  log "Release ${release_values[1]} is healthy. The edge agent will acknowledge it to the cloud."
else
  log "Health gate FAILED after ${HEALTH_TIMEOUT}s — rolling back automatically"
  rollback_previous
fi
