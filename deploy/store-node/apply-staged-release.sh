#!/usr/bin/env bash
set -euo pipefail

# Intentionally host-operated: the edge agent only stages releases and never
# restarts containers or changes the active image on its own.
script_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
release_file="$script_dir/state/pending-release.json"
environment_file="$script_dir/.env"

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

cd "$script_dir"
docker compose --env-file .env pull api edge-agent
docker compose --env-file .env up -d --no-build api edge-agent
echo "Release ${release_values[1]} started. The edge agent will acknowledge it after health checks run."
