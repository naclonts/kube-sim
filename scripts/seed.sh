#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SEEDER_DIR="${REPO_ROOT}/scripts/seeder"
DEFAULT_KUBECONFIG="${REPO_ROOT}/.kwok/clusters/kube-sim/kubeconfig.yaml"
if [[ ! -f "${DEFAULT_KUBECONFIG}" && -f "${REPO_ROOT}/.kwok/clusters/kube-sim/kubeconfig" ]]; then
  DEFAULT_KUBECONFIG="${REPO_ROOT}/.kwok/clusters/kube-sim/kubeconfig"
fi

export KUBECONFIG="${KUBECONFIG:-${DEFAULT_KUBECONFIG}}"
export UV_CACHE_DIR="${REPO_ROOT}/.cache/uv"

PRESET="default-500"
EXTRA_ARGS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --preset)
      PRESET="${2:?--preset requires a value}"
      shift 2
      ;;
    --preset=*)
      PRESET="${1#*=}"
      shift
      ;;
    --kubeconfig)
      export KUBECONFIG="${2:?--kubeconfig requires a value}"
      shift 2
      ;;
    --kubeconfig=*)
      export KUBECONFIG="${1#*=}"
      shift
      ;;
    *)
      EXTRA_ARGS+=("$1")
      shift
      ;;
  esac
done

if [[ ! -f "${KUBECONFIG}" ]]; then
  echo "[seed] ERROR: Kubeconfig not found at ${KUBECONFIG}. Run './scripts/cluster.sh up' first." >&2
  exit 1
fi

if [[ ! -x "${SEEDER_DIR}/.venv/bin/python" ]]; then
  mkdir -p "${UV_CACHE_DIR}"
  uv sync --project "${SEEDER_DIR}" --quiet
fi

exec "${SEEDER_DIR}/.venv/bin/python" -m kube_sim_seeder.cli \
  --preset "${PRESET}" \
  --kubeconfig "${KUBECONFIG}" \
  "${EXTRA_ARGS[@]}"
