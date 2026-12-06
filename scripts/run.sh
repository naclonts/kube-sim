#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export KWOK_WORKDIR="${REPO_ROOT}/.kwok"
export PATH="${REPO_ROOT}/bin:${PATH}"
KWOK_KUBECONFIG="$("${REPO_ROOT}/scripts/cluster.sh" kubeconfig)"
export KUBECONFIG="${KUBECONFIG:-${KWOK_KUBECONFIG}}"
export UV_CACHE_DIR="${REPO_ROOT}/.cache/uv"
export npm_config_cache="${REPO_ROOT}/.cache/npm"

PRESET="${PRESET:-default-500}"
STRATEGY="${STRATEGY:-kueue}"
SCORING="${SCORING:-spread}"
RESEED="${RESEED:-0}"
KEEP_CLUSTER="${KEEP_CLUSTER:-0}"

BACKEND_PID=""
UI_PID=""
CLEANED_UP=0

sync_default_kubeconfig() (
  local config current_context merged
  config="$(realpath -m -- "$1")" || return 1
  mkdir -p "$(dirname "${config}")" || return 1
  current_context="$(kubectl --kubeconfig "${config}" config view -o jsonpath='{.current-context}')" || return 1
  merged="$(mktemp "${config}.XXXXXX")" || return 1
  trap 'rm -f -- "${merged}"' EXIT

  # The first file wins for the KWOK entries. Keep the existing context selection.
  KUBECONFIG="${KWOK_KUBECONFIG}:${config}" kubectl config view --merge --raw > "${merged}" || return 1
  if [[ -n "${current_context}" ]]; then
    kubectl --kubeconfig "${merged}" config set current-context "${current_context}" >/dev/null || return 1
  fi
  if ! cmp -s "${merged}" "${config}"; then
    mv -f -- "${merged}" "${config}" || return 1
  fi
)

cleanup() {
  if [[ "${CLEANED_UP}" -eq 1 ]]; then
    return 0
  fi
  CLEANED_UP=1
  echo ""
  echo "[run] Shutting down kube-sim stack..."

  if [[ -n "${UI_PID}" ]] && kill -0 "${UI_PID}" 2>/dev/null; then
    pkill -TERM -P "${UI_PID}" 2>/dev/null || true
    kill -TERM "${UI_PID}" 2>/dev/null || true
    wait "${UI_PID}" 2>/dev/null || true
  fi

  if [[ -n "${BACKEND_PID}" ]] && kill -0 "${BACKEND_PID}" 2>/dev/null; then
    pkill -TERM -P "${BACKEND_PID}" 2>/dev/null || true
    kill -TERM "${BACKEND_PID}" 2>/dev/null || true
    wait "${BACKEND_PID}" 2>/dev/null || true
  fi

  if [[ "${KEEP_CLUSTER}" != "1" ]]; then
    if [[ -x "${REPO_ROOT}/bin/kwokctl" ]]; then
      "${REPO_ROOT}/bin/kwokctl" stop cluster --name kube-sim </dev/null >/dev/null 2>&1 || true
      echo "[run] KWOK cluster 'kube-sim' paused (state preserved for next 'make run')."
    fi
  else
    echo "[run] KEEP_CLUSTER=1 set; leaving KWOK cluster 'kube-sim' running."
  fi

  echo "[run] Stopped cleanly."
}

trap cleanup SIGINT SIGTERM EXIT

# 1. Ensure KWOK binaries exist
if [[ ! -x "${REPO_ROOT}/bin/kwokctl" || ! -x "${REPO_ROOT}/bin/kwok" ]]; then
  "${REPO_ROOT}/scripts/install-kwok.sh"
fi

# 2. Bootstrap Python virtualenvs & UI dependencies if missing
mkdir -p "${UV_CACHE_DIR}" "${npm_config_cache}"

if [[ ! -x "${REPO_ROOT}/scripts/seeder/.venv/bin/python" ]]; then
  echo "[run] Bootstrapping scripts/seeder virtualenv..."
  uv sync --cache-dir "${UV_CACHE_DIR}" --project "${REPO_ROOT}/scripts/seeder"
fi

if [[ ! -x "${REPO_ROOT}/backend/.venv/bin/uvicorn" ]]; then
  echo "[run] Bootstrapping backend virtualenv..."
  uv sync --cache-dir "${UV_CACHE_DIR}" --project "${REPO_ROOT}/backend"
fi

if [[ ! -d "${REPO_ROOT}/ui/node_modules" ]]; then
  echo "[run] Installing frontend npm dependencies..."
  npm --prefix "${REPO_ROOT}/ui" install
fi

# 3. Start or resume KWOK cluster
"${REPO_ROOT}/scripts/cluster.sh" up
if ! sync_default_kubeconfig "${HOME}/.kube/config"; then
  printf '[run] Could not update the default kubeconfig. Use kubectl --kubeconfig %q\n' "${KWOK_KUBECONFIG}" >&2
fi

# 4. Seed a new cluster or force a reseed
NODE_COUNT="$(kubectl --kubeconfig "${KUBECONFIG}" get nodes --no-headers 2>/dev/null | wc -l | tr -d ' ')"
ACTIVE_PRESET="$(kubectl --kubeconfig "${KUBECONFIG}" get ns kube-sim-workloads -o jsonpath='{.metadata.annotations.kube-sim\.io/active-preset}' 2>/dev/null || true)"
SEEDED_AT="$(kubectl --kubeconfig "${KUBECONFIG}" get ns kube-sim-workloads -o jsonpath='{.metadata.annotations.kube-sim\.io/seeded-at}' 2>/dev/null || true)"
if [[ "${RESEED}" == "1" || ( "${NODE_COUNT}" -eq 0 && -z "${ACTIVE_PRESET}${SEEDED_AT}" ) ]]; then
  echo "[run] Seeding '${PRESET}' with strategy=${STRATEGY} and scoring=${SCORING}..."
  "${REPO_ROOT}/scripts/seed.sh" --preset "${PRESET}" --strategy "${STRATEGY}" --scoring "${SCORING}"
  NODE_COUNT="$(kubectl --kubeconfig "${KUBECONFIG}" get nodes --no-headers 2>/dev/null | wc -l | tr -d ' ')"
else
  echo "[run] Reusing existing cluster (${NODE_COUNT} nodes, preset=${ACTIVE_PRESET:-custom}; pass RESEED=1 to reseed)."
fi

# 5. Launch FastAPI Backend (:8765) & Vite Dev Server (:5173)
echo "[run] Starting FastAPI backend on http://127.0.0.1:8765 ..."
"${REPO_ROOT}/backend/.venv/bin/uvicorn" app.main:app \
  --app-dir "${REPO_ROOT}/backend" \
  --host 127.0.0.1 \
  --port 8765 &
BACKEND_PID=$!

echo "[run] Starting Vite web visualizer on http://127.0.0.1:5173 ..."
npm --prefix "${REPO_ROOT}/ui" run dev -- --host 127.0.0.1 --port 5173 &
UI_PID=$!

# 6. Wait for both HTTP endpoints to respond
for _ in {1..60}; do
  if ! kill -0 "${BACKEND_PID}" 2>/dev/null; then
    echo "[run] ERROR: FastAPI backend exited unexpectedly." >&2
    exit 1
  fi
  if curl -fsS "http://127.0.0.1:8765/api/health" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

for _ in {1..60}; do
  if ! kill -0 "${UI_PID}" 2>/dev/null; then
    echo "[run] ERROR: Vite dev server exited unexpectedly." >&2
    exit 1
  fi
  if curl -fsS "http://127.0.0.1:5173" >/dev/null 2>&1; then
    break
  fi
  sleep 0.25
done

echo ""
echo "===================================================================="
echo "  kube-sim running at http://127.0.0.1:5173 — press Ctrl+C to stop"
echo "  Backend API: http://127.0.0.1:8765/api/health"
echo "  Kubeconfig:  ${KUBECONFIG}"
echo "===================================================================="
echo ""

wait -n "${BACKEND_PID}" "${UI_PID}"
