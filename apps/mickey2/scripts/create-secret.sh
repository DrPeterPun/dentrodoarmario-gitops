#!/usr/bin/env bash
# Create (or update) the mickey2-production secret.
# The Discord token is not committed. Run this on a machine that can reach
# the cluster, after you have the bot token:
#
#   apps/mickey2/scripts/create-secret.sh /path/to/Mickey2/.env
#   apps/mickey2/scripts/create-secret.sh /path/to/bt.zip
#   DISCORD_TOKEN=... apps/mickey2/scripts/create-secret.sh
#
# Optional, for private GHCR images:
#   GHCR_USER=... GHCR_TOKEN=... apps/mickey2/scripts/create-secret.sh
set -euo pipefail

NS=mickey2-production
SRC="${1:-}"
TMP_ENV="$(mktemp)"
trap 'rm -f "$TMP_ENV"' EXIT

python3 - "$TMP_ENV" "${SRC}" "${DISCORD_TOKEN:-}" "${MERLIN_URL:-}" "${MINECRAFT_IP:-}" "${EXCEL_MARATONA:-}" <<'PY'
import os
import sys
import zipfile
from pathlib import Path

dest, src, token, merlin, minecraft, excel = sys.argv[1:7]
data = {}

def parse_env_text(text: str) -> dict:
    parsed = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        if "=" not in line:
            if line and "DISCORD_TOKEN" not in parsed:
                parsed["DISCORD_TOKEN"] = line
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        parsed[key] = value
    return parsed

if src:
    path = Path(src)
    if not path.is_file():
        sys.exit(f"not a file: {src}")
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if not names:
                sys.exit(f"empty zip: {src}")
            text = archive.read(names[0]).decode("utf-8")
        data.update(parse_env_text(text))
    else:
        data.update(parse_env_text(path.read_text(encoding="utf-8")))

if token:
    data["DISCORD_TOKEN"] = token
if merlin:
    data["MERLIN_URL"] = merlin
if minecraft:
    data["MINECRAFT_IP"] = minecraft
if excel:
    data["EXCEL_MARATONA"] = excel

data.setdefault(
    "MERLIN_URL",
    "http://second-star-api.second-star-production.svc.cluster.local:3010",
)
data.setdefault("MINECRAFT_IP", "minecraft.pbpereira.pt")
data["MERLIN_URL"] = data["MERLIN_URL"].rstrip("/")

if not data.get("DISCORD_TOKEN"):
    sys.exit("missing DISCORD_TOKEN (pass a .env, a zip, or DISCORD_TOKEN=...)")

with open(dest, "w", encoding="utf-8") as handle:
    for key in sorted(data):
        if data[key] == "":
            continue
        handle.write(f"{key}={data[key]}\n")

print("secret keys:", ", ".join(sorted(k for k in data if data[k] != "")))
PY

kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f -
kubectl create secret generic mickey2-env \
  --namespace "$NS" \
  --from-env-file "$TMP_ENV" \
  --dry-run=client -o yaml | kubectl apply -f -

if [[ -n "${GHCR_USER:-}" && -n "${GHCR_TOKEN:-}" ]]; then
  kubectl create secret docker-registry ghcr-pull \
    --namespace "$NS" \
    --docker-server=ghcr.io \
    --docker-username="$GHCR_USER" \
    --docker-password="$GHCR_TOKEN" \
    --dry-run=client -o yaml | kubectl apply -f -
  echo "updated ghcr-pull"
elif kubectl get secret ghcr-pull -n second-star-production >/dev/null 2>&1; then
  kubectl get secret ghcr-pull -n second-star-production -o json \
    | python3 -c '
import json, sys
secret = json.load(sys.stdin)
meta = secret["metadata"]
secret["metadata"] = {"name": meta["name"], "namespace": "mickey2-production"}
json.dump(secret, sys.stdout)
' | kubectl apply -f -
  echo "copied ghcr-pull from second-star-production"
else
  echo "ghcr-pull was not changed. Set GHCR_USER and GHCR_TOKEN to create it."
fi
