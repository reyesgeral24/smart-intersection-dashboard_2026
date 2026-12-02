#!/usr/bin/env bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$root"

environment=".venv-dashboard"
python="$environment/bin/python"
if [[ ! -x "$python" ]]; then
  python3 -m venv "$environment"
fi

if ! "$python" -c 'import sys; raise SystemExit(not (sys.implementation.name == "cpython" and (3, 10) <= sys.version_info[:2] <= (3, 13)))'; then
  echo "Use CPython 3.10 through 3.13, then recreate .venv-dashboard." >&2
  exit 1
fi

stamp="$environment/dashboard-requirements.sha256"
requirements_hash="$(sha256sum requirements.txt | cut -d' ' -f1)"
installed_hash=""
if [[ -f "$stamp" ]]; then
  read -r installed_hash < "$stamp" || true
fi
if [[ "$installed_hash" != "$requirements_hash" ]]; then
  "$python" -m pip install -r requirements.txt
  printf '%s\n' "$requirements_hash" > "$stamp"
fi

for name in robots local; do
  if [[ ! -f "config/$name.json" ]]; then
    cp "config/$name.example.json" "config/$name.json"
  fi
done

export PYTHONPATH="$root/src:$root"
url="http://127.0.0.1:8000"
if "$python" -c 'import json; from urllib.request import urlopen; health = json.load(urlopen("http://127.0.0.1:8000/api/health", timeout=1)); raise SystemExit(not (health.get("ok") and health.get("automatic_movement") is not None))' >/dev/null 2>&1; then
  if command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$url" >/dev/null 2>&1 || echo "Open $url in your browser."
  else
    echo "Open $url in your browser."
  fi
  exit 0
fi

"$python" -m uvicorn smart_intersection.app:app --host 127.0.0.1 --port 8000 &
server_pid=$!
cleanup() {
  if kill -0 "$server_pid" 2>/dev/null; then
    kill -INT "$server_pid" 2>/dev/null || true
    wait "$server_pid" || true
  fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

ready=false
for ((attempt = 0; attempt < 50; attempt++)); do
  if "$python" -c 'import json; from urllib.request import urlopen; health = json.load(urlopen("http://127.0.0.1:8000/api/health", timeout=.4)); raise SystemExit(not (health.get("ok") and health.get("automatic_movement") is not None))' >/dev/null 2>&1; then
    ready=true
    break
  fi
  if ! kill -0 "$server_pid" 2>/dev/null; then
    wait "$server_pid"
  fi
  sleep .1
done

if [[ "$ready" != true ]]; then
  echo "Dashboard did not start on 127.0.0.1:8000. Check whether another process is using port 8000." >&2
  exit 1
fi

if command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$url" >/dev/null 2>&1 || echo "Open $url in your browser."
else
  echo "Open $url in your browser."
fi
wait "$server_pid"
