#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export KWOK_WORKDIR="${REPO_ROOT}/.kwok"
export PATH="${REPO_ROOT}/bin:${PATH}"

CLUSTER_NAME="kube-sim"
CONFIG_PATH="${REPO_ROOT}/infra/kwok/kwokctl-config.yaml"
KWOK_BIN="${REPO_ROOT}/bin/kwok"
CLUSTER_DIR="${KWOK_WORKDIR}/clusters/${CLUSTER_NAME}"
KUBECONFIG_PATH="${CLUSTER_DIR}/kubeconfig"
WORKLOAD_NS="kube-sim-workloads"

ensure_binaries() {
  if [[ ! -x "${REPO_ROOT}/bin/kwokctl" || ! -x "${KWOK_BIN}" ]]; then
    "${REPO_ROOT}/scripts/install-kwok.sh"
  fi
}

cluster_exists() {
  kwokctl get clusters 2>/dev/null | grep -Fxq "${CLUSTER_NAME}"
}

sync_kubeconfig() {
  if cluster_exists; then
    mkdir -p "${CLUSTER_DIR}"
    kwokctl get kubeconfig --name "${CLUSTER_NAME}" > "${KUBECONFIG_PATH}"
    chmod 600 "${KUBECONFIG_PATH}"
  fi
}

apiserver_ready() {
  [[ -f "${KUBECONFIG_PATH}" ]] && \
    kubectl --kubeconfig "${KUBECONFIG_PATH}" --request-timeout=3s get --raw=/readyz >/dev/null 2>&1
}

wait_for_apiserver() {
  local attempts=60
  for ((i = 1; i <= attempts; i++)); do
    sync_kubeconfig
    if apiserver_ready; then
      return 0
    fi
    sleep 1
  done
  echo "[cluster] ERROR: kube-apiserver did not become ready within ${attempts}s" >&2
  return 1
}

ensure_namespace() {
  if ! kubectl --kubeconfig "${KUBECONFIG_PATH}" get namespace "${WORKLOAD_NS}" >/dev/null 2>&1; then
    kubectl --kubeconfig "${KUBECONFIG_PATH}" create namespace "${WORKLOAD_NS}" >/dev/null
  fi
}

create_cluster() {
  kwokctl create cluster \
    --name "${CLUSTER_NAME}" \
    --runtime=binary \
    --config="${CONFIG_PATH}" \
    --kwok-controller-binary="${KWOK_BIN}" \
    --wait 120s \
    --timeout 240s </dev/null
}

cmd_up() {
  ensure_binaries
  mkdir -p "${KWOK_WORKDIR}"

  if cluster_exists; then
    sync_kubeconfig
    if apiserver_ready; then
      echo "[cluster] Cluster '${CLUSTER_NAME}' is already running."
    else
      echo "[cluster] Starting existing KWOK cluster '${CLUSTER_NAME}'..."
      if ! kwokctl start cluster --name "${CLUSTER_NAME}" --wait 60s --timeout 90s </dev/null; then
        echo "[cluster] Recreating unhealthy cluster '${CLUSTER_NAME}'..."
        kwokctl delete cluster --name "${CLUSTER_NAME}" </dev/null || true
        create_cluster
      fi
    fi
  else
    echo "[cluster] Creating KWOK cluster '${CLUSTER_NAME}' (--runtime=binary)..."
    create_cluster
  fi

  wait_for_apiserver
  ensure_namespace

  echo "[cluster] Cluster '${CLUSTER_NAME}' is UP and ready."
  echo "[cluster] Namespace '${WORKLOAD_NS}' verified."
  echo "[cluster] KUBECONFIG=${KUBECONFIG_PATH}"
}

cmd_stop() {
  if [[ ! -x "${REPO_ROOT}/bin/kwokctl" ]]; then
    echo "[cluster] Cluster '${CLUSTER_NAME}' is not installed/running."
    return 0
  fi
  if cluster_exists; then
    if apiserver_ready; then
      echo "[cluster] Stopping KWOK cluster '${CLUSTER_NAME}'..."
      kwokctl stop cluster --name "${CLUSTER_NAME}" </dev/null
      echo "[cluster] Cluster '${CLUSTER_NAME}' stopped (state preserved)."
    else
      # Call stop idempotently in case individual child daemons are still running
      kwokctl stop cluster --name "${CLUSTER_NAME}" </dev/null >/dev/null 2>&1 || true
      echo "[cluster] Cluster '${CLUSTER_NAME}' is already stopped."
    fi
  else
    echo "[cluster] Cluster '${CLUSTER_NAME}' does not exist."
  fi
}

cmd_down() {
  if [[ ! -x "${REPO_ROOT}/bin/kwokctl" ]]; then
    echo "[cluster] Cluster '${CLUSTER_NAME}' is already down."
    return 0
  fi
  if cluster_exists; then
    echo "[cluster] Deleting KWOK cluster '${CLUSTER_NAME}'..."
    kwokctl delete cluster --name "${CLUSTER_NAME}" </dev/null
    echo "[cluster] Cluster '${CLUSTER_NAME}' deleted."
  else
    echo "[cluster] Cluster '${CLUSTER_NAME}' is already down."
  fi
}

cmd_status() {
  if [[ ! -x "${REPO_ROOT}/bin/kwokctl" ]] || ! cluster_exists; then
    echo "[cluster] STATUS: down (cluster '${CLUSTER_NAME}' does not exist)"
    return 0
  fi

  if [[ ! -f "${KUBECONFIG_PATH}" ]]; then
    sync_kubeconfig
  fi

  if ! apiserver_ready; then
    echo "[cluster] STATUS: stopped (cluster '${CLUSTER_NAME}' exists, control plane stopped)"
    return 0
  fi

  local nodes pods preset
  nodes="$(kubectl --kubeconfig "${KUBECONFIG_PATH}" get nodes --no-headers 2>/dev/null | wc -l | tr -d ' ')"
  pods="$(kubectl --kubeconfig "${KUBECONFIG_PATH}" -n "${WORKLOAD_NS}" get pods --no-headers 2>/dev/null | wc -l | tr -d ' ')"
  preset="$(kubectl --kubeconfig "${KUBECONFIG_PATH}" get ns "${WORKLOAD_NS}" -o jsonpath='{.metadata.annotations.kube-sim\.io/active-preset}' 2>/dev/null || true)"

  echo "[cluster] STATUS: up"
  echo "[cluster] KUBECONFIG: ${KUBECONFIG_PATH}"
  echo "[cluster] NODES: ${nodes}"
  echo "[cluster] WORKLOAD_PODS (${WORKLOAD_NS}): ${pods}"
  echo "[cluster] ACTIVE_PRESET: ${preset:-none}"
}

cmd_kubeconfig() {
  echo "${KUBECONFIG_PATH}"
}

ACTION="${1:-status}"
case "${ACTION}" in
  up)
    cmd_up
    ;;
  stop)
    cmd_stop
    ;;
  down)
    cmd_down
    ;;
  status)
    cmd_status
    ;;
  kubeconfig)
    cmd_kubeconfig
    ;;
  *)
    echo "Usage: $0 {up|stop|down|status|kubeconfig}" >&2
    exit 2
    ;;
esac
