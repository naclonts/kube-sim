#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export KWOK_WORKDIR="${REPO_ROOT}/.kwok"
export PATH="${REPO_ROOT}/bin:${PATH}"

stop_port() {
  local port="$1"
  local label="$2"
  if command -v fuser >/dev/null 2>&1 && fuser "${port}/tcp" >/dev/null 2>&1; then
    echo "[stop] Stopping ${label} on :${port}..."
    fuser -k -TERM "${port}/tcp" >/dev/null 2>&1 || true
    for _ in {1..20}; do
      if ! fuser "${port}/tcp" >/dev/null 2>&1; then
        break
      fi
      sleep 0.1
    done
    if fuser "${port}/tcp" >/dev/null 2>&1; then
      fuser -k -KILL "${port}/tcp" >/dev/null 2>&1 || true
    fi
  else
    echo "[stop] ${label} (:5173/:8765 check -> :${port}) is not running."
  fi
}

stop_port 5173 "Vite UI"
stop_port 8765 "FastAPI backend"

if [[ "${DELETE_CLUSTER:-0}" == "1" ]]; then
  "${REPO_ROOT}/scripts/cluster.sh" down
else
  "${REPO_ROOT}/scripts/cluster.sh" stop
fi

echo "[stop] All kube-sim background processes are stopped."
