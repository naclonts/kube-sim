#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export KWOK_WORKDIR="${REPO_ROOT}/.kwok"
export PATH="${REPO_ROOT}/bin:${PATH}"

CLUSTER_NAME="kube-sim"
CONFIG_PATH="${REPO_ROOT}/infra/kwok/kwokctl-config.yaml"
SCHEDULER_CONFIG_PATH="${REPO_ROOT}/infra/kwok/kube-scheduler-config.yaml"
CLUSTER_DIR="${KWOK_WORKDIR}/clusters/${CLUSTER_NAME}"
# Canonical host kubeconfig written by kwokctl (--runtime=docker).
# NEVER overwrite ${CLUSTER_DIR}/kubeconfig (bind-mounted into control-plane containers!).
KUBECONFIG_PATH="${CLUSTER_DIR}/kubeconfig.yaml"
CONTEXT_KUBECONFIG_PATH="${KWOK_WORKDIR}/kubeconfig"
ACTIVE_PROFILE_FILE="${CLUSTER_DIR}/active-profile"
WORKLOAD_NS="kube-sim-workloads"

PROFILE="default"
ENABLE_KUEUEVIZ="${ENABLE_KUEUEVIZ:-0}"

ensure_binaries() {
  if [[ ! -x "${REPO_ROOT}/bin/kwokctl" ]]; then
    "${REPO_ROOT}/scripts/install-kwok.sh"
  fi
}

cluster_exists() {
  kwokctl get clusters 2>/dev/null | grep -Fxq "${CLUSTER_NAME}"
}

apiserver_ready() {
  [[ -f "${KUBECONFIG_PATH}" ]] && \
    kubectl --kubeconfig "${KUBECONFIG_PATH}" --request-timeout=3s get --raw=/readyz >/dev/null 2>&1
}

wait_for_apiserver() {
  local attempts=90
  for ((i = 1; i <= attempts; i++)); do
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

ensure_priority_classes() {
  kubectl --kubeconfig "${KUBECONFIG_PATH}" apply -f - >/dev/null <<'EOF'
apiVersion: scheduling.k8s.io/v1
kind: PriorityClass
metadata:
  name: kube-sim-critical
value: 1000
globalDefault: false
description: "Critical frontier pretraining and production inference workloads"
---
apiVersion: scheduling.k8s.io/v1
kind: PriorityClass
metadata:
  name: kube-sim-critical-nonpreempting
value: 1000
globalDefault: false
preemptionPolicy: Never
description: "Critical comparison workload that waits for explicit capacity changes"
---
apiVersion: scheduling.k8s.io/v1
kind: PriorityClass
metadata:
  name: kube-sim-high
value: 500
globalDefault: false
description: "High-priority training and realtime inference workloads"
---
apiVersion: scheduling.k8s.io/v1
kind: PriorityClass
metadata:
  name: kube-sim-normal
value: 100
globalDefault: true
description: "Standard batch, finetuning, and interactive workloads"
---
apiVersion: scheduling.k8s.io/v1
kind: PriorityClass
metadata:
  name: kube-sim-spot
value: 10
globalDefault: false
description: "Opportunistic / spot workloads subject to cohort preemption"
EOF
}

wait_for_kueue_and_jobset() {
  echo "[cluster] Waiting for Kueue & JobSet CRDs and webhooks to become ready..."
  local crds=(
    "clusterqueues.kueue.x-k8s.io"
    "localqueues.kueue.x-k8s.io"
    "resourceflavors.kueue.x-k8s.io"
    "topologies.kueue.x-k8s.io"
    "workloads.kueue.x-k8s.io"
    "jobsets.jobset.x-k8s.io"
  )
  local attempts=90
  for crd in "${crds[@]}"; do
    local found=0
    for ((i = 1; i <= attempts; i++)); do
      if kubectl --kubeconfig "${KUBECONFIG_PATH}" get crd "${crd}" >/dev/null 2>&1; then
        found=1
        break
      fi
      sleep 1
    done
    if [[ "${found}" -ne 1 ]]; then
      echo "[cluster] ERROR: CRD '${crd}' was not registered within ${attempts}s" >&2
      return 1
    fi
    kubectl --kubeconfig "${KUBECONFIG_PATH}" wait --for=condition=Established "crd/${crd}" --timeout=30s >/dev/null
  done

  # If kueue-controller-manager Deployment exists in kueue-system, wait for rollout;
  # also verify live webhook roundtrip via server-side dry-run so container-mode KWOK addons are 100% ready.
  if kubectl --kubeconfig "${KUBECONFIG_PATH}" -n kueue-system get deploy kueue-controller-manager >/dev/null 2>&1; then
    kubectl --kubeconfig "${KUBECONFIG_PATH}" -n kueue-system rollout status deploy/kueue-controller-manager --timeout=60s >/dev/null 2>&1 || true
  fi

  local webhook_ok=0
  for ((i = 1; i <= attempts; i++)); do
    if kubectl --kubeconfig "${KUBECONFIG_PATH}" create --dry-run=server -f - >/dev/null 2>&1 <<EOF
apiVersion: kueue.x-k8s.io/v1beta2
kind: ResourceFlavor
metadata:
  name: probe-rf-readiness
spec: {}
EOF
    then
      if kubectl --kubeconfig "${KUBECONFIG_PATH}" -n "${WORKLOAD_NS}" create --dry-run=server -f - >/dev/null 2>&1 <<EOF
apiVersion: jobset.x-k8s.io/v1alpha2
kind: JobSet
metadata:
  name: probe-jobset-readiness
  namespace: ${WORKLOAD_NS}
spec:
  replicatedJobs:
    - name: workers
      replicas: 1
      template:
        spec:
          parallelism: 1
          completions: 1
          template:
            spec:
              restartPolicy: Never
              containers:
                - name: worker
                  image: registry.k8s.io/pause:3.10
EOF
      then
        webhook_ok=1
        break
      fi
    fi
    sleep 1
  done

  if [[ "${webhook_ok}" -ne 1 ]]; then
    echo "[cluster] ERROR: Kueue / JobSet admission webhooks did not become ready within ${attempts}s" >&2
    return 1
  fi
}

desired_profile_stamp() {
  echo "profile=${PROFILE};kueueviz=${ENABLE_KUEUEVIZ}"
}

needs_cluster_recreate() {
  local kwok_yaml="${CLUSTER_DIR}/kwok.yaml"
  local internal_kc="${CLUSTER_DIR}/kubeconfig"

  if [[ ! -f "${kwok_yaml}" || ! -f "${KUBECONFIG_PATH}" || ! -f "${internal_kc}" ]]; then
    return 0
  fi
  # Legacy binary cluster check
  if grep -Eq '^[[:space:]]*runtime:[[:space:]]*binary' "${kwok_yaml}"; then
    return 0
  fi
  if ! grep -Eq '^[[:space:]]*runtime:[[:space:]]*docker' "${kwok_yaml}"; then
    return 0
  fi
  # Guard against legacy corrupted container kubeconfig (overwritten with 127.0.0.1)
  if ! grep -q "kwok-${CLUSTER_NAME}-kube-apiserver" "${internal_kc}"; then
    return 0
  fi
  # Profile / kueueviz mismatch check
  local current_stamp=""
  if [[ -f "${ACTIVE_PROFILE_FILE}" ]]; then
    current_stamp="$(cat "${ACTIVE_PROFILE_FILE}" 2>/dev/null || true)"
  else
    return 0
  fi
  if [[ "${current_stamp}" != "$(desired_profile_stamp)" ]]; then
    return 0
  fi
  return 1
}

create_cluster() {
  local enable_list="kueue,jobset"
  if [[ "${PROFILE}" == "scheduler-plugins" ]]; then
    enable_list="scheduler-plugins,kueue,jobset"
  fi
  if [[ "${ENABLE_KUEUEVIZ}" == "1" ]]; then
    enable_list="${enable_list},kueueviz"
  fi

  local create_args=(
    --name "${CLUSTER_NAME}"
    --runtime=docker
    --config="${CONFIG_PATH}"
    --kubeconfig="${CONTEXT_KUBECONFIG_PATH}"
    --enable="${enable_list}"
    --wait 120s
    --timeout 300s
  )

  if [[ "${PROFILE}" == "default" ]]; then
    create_args+=(
      --kube-scheduler-config="${SCHEDULER_CONFIG_PATH}"
      --kube-runtime-config="scheduling.k8s.io/v1alpha2=true"
      --kube-feature-gates="GenericWorkload=true,GangScheduling=true,WorkloadWithJob=true"
    )
  elif [[ "${PROFILE}" == "scheduler-plugins" ]]; then
    # scheduler-plugins image uses its own scheduler config and K8s minor build
    create_args+=(
      --kube-scheduler-config=""
      --kube-runtime-config=""
      --kube-feature-gates=""
    )
  else
    echo "[cluster] ERROR: Unsupported cluster profile '${PROFILE}' (expected 'default' or 'scheduler-plugins')" >&2
    exit 2
  fi

  kwokctl create cluster "${create_args[@]}" </dev/null
  mkdir -p "${CLUSTER_DIR}"
  chmod 600 "${KUBECONFIG_PATH}" 2>/dev/null || true
  desired_profile_stamp > "${ACTIVE_PROFILE_FILE}"
}

cmd_up() {
  ensure_binaries
  mkdir -p "${KWOK_WORKDIR}"

  if cluster_exists; then
    if needs_cluster_recreate; then
      echo "[cluster] Existing cluster '${CLUSTER_NAME}' uses legacy runtime or different profile; recreating (--runtime=docker, profile=${PROFILE})..."
      kwokctl stop cluster --name "${CLUSTER_NAME}" </dev/null >/dev/null 2>&1 || true
      kwokctl delete cluster --name "${CLUSTER_NAME}" --kubeconfig="${CONTEXT_KUBECONFIG_PATH}" </dev/null || true
      create_cluster
    elif apiserver_ready; then
      echo "[cluster] Cluster '${CLUSTER_NAME}' (profile=${PROFILE}) is already running."
    else
      echo "[cluster] Starting existing Docker KWOK cluster '${CLUSTER_NAME}' (profile=${PROFILE})..."
      if ! kwokctl start cluster --name "${CLUSTER_NAME}" --wait 90s --timeout 180s </dev/null; then
        echo "[cluster] Recreating unhealthy cluster '${CLUSTER_NAME}'..."
        kwokctl delete cluster --name "${CLUSTER_NAME}" --kubeconfig="${CONTEXT_KUBECONFIG_PATH}" </dev/null || true
        create_cluster
      fi
    fi
  else
    echo "[cluster] Creating Docker KWOK cluster '${CLUSTER_NAME}' (--runtime=docker, profile=${PROFILE})..."
    create_cluster
  fi

  wait_for_apiserver
  ensure_namespace
  ensure_priority_classes
  wait_for_kueue_and_jobset

  echo "[cluster] Cluster '${CLUSTER_NAME}' is UP and ready (--runtime=docker, profile=${PROFILE})."
  echo "[cluster] Namespace '${WORKLOAD_NS}' & PriorityClasses verified; Kueue & JobSet webhooks ready."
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
    kwokctl delete cluster --name "${CLUSTER_NAME}" --kubeconfig="${CONTEXT_KUBECONFIG_PATH}" </dev/null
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

  if ! apiserver_ready; then
    echo "[cluster] STATUS: stopped (cluster '${CLUSTER_NAME}' exists, control plane stopped)"
    return 0
  fi

  local nodes pods preset strategy scoring profile_stamp
  nodes="$(kubectl --kubeconfig "${KUBECONFIG_PATH}" get nodes --no-headers 2>/dev/null | wc -l | tr -d ' ')"
  pods="$(kubectl --kubeconfig "${KUBECONFIG_PATH}" -n "${WORKLOAD_NS}" get pods --no-headers 2>/dev/null | wc -l | tr -d ' ')"
  preset="$(kubectl --kubeconfig "${KUBECONFIG_PATH}" get ns "${WORKLOAD_NS}" -o jsonpath='{.metadata.annotations.kube-sim\.io/active-preset}' 2>/dev/null || true)"
  strategy="$(kubectl --kubeconfig "${KUBECONFIG_PATH}" get ns "${WORKLOAD_NS}" -o jsonpath='{.metadata.annotations.kube-sim\.io/active-strategy}' 2>/dev/null || true)"
  scoring="$(kubectl --kubeconfig "${KUBECONFIG_PATH}" get ns "${WORKLOAD_NS}" -o jsonpath='{.metadata.annotations.kube-sim\.io/scoring-profile}' 2>/dev/null || true)"
  profile_stamp="$(cat "${ACTIVE_PROFILE_FILE}" 2>/dev/null || echo "unknown")"

  echo "[cluster] STATUS: up"
  echo "[cluster] CLUSTER_PROFILE: ${profile_stamp}"
  echo "[cluster] KUBECONFIG: ${KUBECONFIG_PATH}"
  echo "[cluster] NODES: ${nodes}"
  echo "[cluster] WORKLOAD_PODS (${WORKLOAD_NS}): ${pods}"
  echo "[cluster] ACTIVE_PRESET: ${preset:-none}"
  echo "[cluster] ACTIVE_STRATEGY: ${strategy:-none}"
  echo "[cluster] SCORING_PROFILE: ${scoring:-none}"
}

cmd_kubeconfig() {
  echo "${KUBECONFIG_PATH}"
}

ACTION="${1:-status}"
if [[ $# -gt 0 ]]; then
  shift
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --profile)
      PROFILE="${2:?--profile requires a value}"
      shift 2
      ;;
    --profile=*)
      PROFILE="${1#*=}"
      shift
      ;;
    *)
      echo "Unknown option: $1" >&2
      echo "Usage: $0 {up|stop|down|status|kubeconfig} [--profile <default|scheduler-plugins>]" >&2
      exit 2
      ;;
  esac
done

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
    echo "Usage: $0 {up|stop|down|status|kubeconfig} [--profile <default|scheduler-plugins>]" >&2
    exit 2
    ;;
esac
