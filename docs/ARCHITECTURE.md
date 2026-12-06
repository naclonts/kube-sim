# `kube-sim` — Phase 1 Architecture & Implementation Contract

This document is the **authoritative technical specification** for Phase 1 of `kube-sim`. Parallel implementation agents MUST follow the directory ownership boundaries, Kubernetes label/annotation conventions, CLI contracts, ports, and TypeScript/JSON schemas defined below verbatim so all components integrate cleanly on the first run.

---

## 1. Strict Directory Ownership Boundaries (Zero Conflict Contract)

Phase 1 is split into **three isolated work packages**. Do **not** create or edit files outside your assigned paths.

| Work Package | Owned Paths | Forbidden Paths |
| :--- | :--- | :--- |
| **WP-A: Cluster Infra & Scenario Seeder** | `infra/**`, `scripts/**`, `Makefile`, `README.md`, `.gitignore` (plus gitignored runtime dirs `./bin/`, `./.kwok/`) | `backend/**`, `ui/**`, `docs/ARCHITECTURE.md` |
| **WP-B: Backend Bridge, Simulator & Metrics** | `backend/**` (`backend/pyproject.toml`, `backend/app/**`, `backend/tests/**`) | `infra/**`, `scripts/**`, `ui/**`, `Makefile`, `docs/ARCHITECTURE.md` |
| **WP-C: High-Scale Web Visualizer** | `ui/**` (`ui/package.json`, `ui/vite.config.ts`, `ui/index.html`, `ui/src/**`) | `infra/**`, `scripts/**`, `backend/**`, `Makefile`, `docs/ARCHITECTURE.md` |

---

## 2. Runtime Paths, Ports & Process Contract

| Resource | Canonical Value |
| :--- | :--- |
| **Repository Root** | `<repo-root>` (`$PWD`) |
| **KWOK Binaries** | `./bin/kwokctl` & `./bin/kwok` (`v0.8.0`, `linux/amd64`) |
| **KWOK Workdir (`KWOK_WORKDIR`)** | `./.kwok` (`$PWD/.kwok`) |
| **Cluster Name** | `kube-sim` (`--runtime=binary`) |
| **Default Kubeconfig Path** | `./.kwok/clusters/kube-sim/kubeconfig` |
| **Workload Namespace** | `kube-sim-workloads` |
| **Seeder CLI Entrypoint** | `./scripts/seed.sh --preset <preset_id>` |
| **Backend Server (`uvicorn`)** | `http://127.0.0.1:8765` |
| **Frontend Dev Server (`vite`)** | `http://127.0.0.1:5173` (proxies `/api` -> `http://127.0.0.1:8765` and `/ws` -> `ws://127.0.0.1:8765`) |

### Sandbox & Loopback Execution Notes
- Local Docker daemon is unavailable; **always use `kwokctl --runtime=binary`**.
- Network-fetching steps (`scripts/install-kwok.sh`, initial `kwokctl create cluster --runtime=binary` fetching upstream K8s binaries into `.kwok/cache`, `uv sync`, `npm install`) and persistent host-loopback background processes (`kwokctl`, `uvicorn`, `vite`) must run with `BypassSandbox: true` when executed via agent tool calls so daemons persist across commands and share host `127.0.0.1`.

---

## 3. Infrastructure & Scenario Seeder Contract (WP-A)

### 3.1 Scripts & `Makefile` Targets
WP-A MUST provide executable (`chmod +x`) scripts:
1. `./scripts/install-kwok.sh`: Idempotently downloads `kwokctl-linux-amd64` and `kwok-linux-amd64` (`v0.8.0`) from `https://github.com/kubernetes-sigs/kwok/releases/download/v0.8.0/...` into `./bin/kwokctl` and `./bin/kwok`.
2. `./scripts/cluster.sh <up|down|status|kubeconfig>`:
   - Sets `export KWOK_WORKDIR="${REPO_ROOT}/.kwok"` and `export PATH="${REPO_ROOT}/bin:$PATH"`.
   - `up`: Creates cluster `kube-sim` with `--runtime=binary --config="${REPO_ROOT}/infra/kwok/kwokctl-config.yaml"` if not already running, waits for `kube-apiserver` readiness, ensures namespace `kube-sim-workloads` exists, and prints kubeconfig location.
   - Tuned `infra/kwok/kwokctl-config.yaml`: Configure elevated QPS/burst on `kube-apiserver`, `kube-controller-manager`, `kube-scheduler`, and `kwok` (e.g., `--kube-api-qps=500`, `--kube-api-burst=1000` on scheduler/controller/kwok, and `--max-requests-inflight=1600 --max-mutating-requests-inflight=800` on `kube-apiserver`) so 500–5,000 nodes seed in seconds without client-side throttling.
3. `./scripts/seed.sh --preset <preset_id>`:
   - Runs the standalone Python seeder (`uv run --project "${REPO_ROOT}/scripts/seeder" ...`) against `KUBECONFIG` (defaulting to `./.kwok/clusters/kube-sim/kubeconfig`).
   - Cleanly deletes existing Pods in `kube-sim-workloads` and reconciles/replaces simulated KWOK Nodes (`kwok.x-k8s.io/node=fake`), records the active preset on namespace `kube-sim-workloads` annotation `kube-sim.io/active-preset: "<preset_id>"`, seeds Nodes + `/status` capacities, and seeds Workloads.
4. Root `Makefile` targets: `install-kwok`, `cluster-up`, `cluster-down`, `seed` (`PRESET ?= default-500`), `backend-dev`, `ui-dev`, `test`.

### 3.2 Required Scenario Presets
| `preset_id` | Node Count | Topology (`Spines × Racks`) | Characteristics |
| :--- | :--- | :--- | :--- |
| `empty` | `0` | — | Starts with no simulated nodes or workloads. |
| `default-500` | `500` | `4 Spines × 20 Racks` (5–8 nodes/rack) | Balanced fleet (`120` `h100-whole`, `100` `a100-whole`, `80` `a100-mig`, `80` `l40s-whole`, `60` `l4-shared`, `60` `cpu-standard`). ~1,100 Running pods across ~120 logical workloads, ~6 Pending gang-gated workloads (~28 pods), and ~24 Unschedulable workloads spanning **all 5 failure archetypes**. |
| `fragmented-hotspot` | `500` | `4 Spines × 20 Racks` | Heavy post-churn GPU fragmentation (`1–2` free GPUs scattered across dozens of H100/A100 nodes), heavy CPU/RAM stranding on L40S nodes, high idle-hoarder ratio, and heavy multi-GPU queue pressure. |
| `stress-2500` | `2500` | `8 Spines × 64 Racks` | Scale preset with 2,500 nodes across all 6 pools, ~4,500 Running pods (grouped into ~250 logical workloads) + ~40 Pending/Unschedulable workloads. |
| `stress-5000` | `5000` | `10 Spines × 125 Racks` | Maximum UI & backend stress preset with 5,000 nodes, ~8,000 Running pods (grouped into ~350 logical workloads) + ~60 Pending/Unschedulable workloads. |

### 3.3 Exact Kubernetes `Node` Schema
Every seeded `Node` MUST include:

**Metadata Annotations**:
```yaml
metadata:
  annotations:
    kwok.x-k8s.io/node: "fake"
    # Required ONLY when kube-sim.io/gpu-mode == "mig": JSON array mapping each physical GPU to its MIG slice profiles
    kube-sim.io/mig-layout: '[{"gpu":0,"slices":["3g.40gb","3g.40gb"]},{"gpu":1,"slices":["1g.10gb","1g.10gb","1g.10gb","1g.10gb","1g.10gb","1g.10gb","1g.10gb"]}]'
    # Required ONLY when kube-sim.io/gpu-mode == "time-sliced": slots per physical GPU
    kube-sim.io/time-slice-replicas: "4"
```

**Metadata Labels**:
```yaml
metadata:
  labels:
    kubernetes.io/os: "linux"
    kubernetes.io/arch: "amd64"
    kubernetes.io/hostname: "<node-name>"
    topology.kubernetes.io/zone: "us-sim-1a"
    kube-sim.io/spine: "spine-00"                 # e.g. spine-00 .. spine-09
    topology.kubernetes.io/rack: "rack-s00-r00"   # e.g. rack-s00-r00
    kube-sim.io/node-pool: "h100-whole"           # h100-whole | a100-whole | a100-mig | l40s-whole | l4-shared | cpu-standard
    kube-sim.io/network-tier: "infiniband-ndr"    # infiniband-ndr | roce-400g | eth-100g
    nvidia.com/gpu.present: "true"                # "true" | "false"
    nvidia.com/gpu.product: "NVIDIA-H100-80GB"    # NVIDIA-H100-80GB | NVIDIA-A100-80GB | NVIDIA-L40S-48GB | NVIDIA-L4-24GB | NONE
    nvidia.com/gpu.memory: "81920"                # MiB per physical GPU: "81920" | "49152" | "24576" | "0"
    nvidia.com/gpu.count: "8"                     # Physical GPUs on node: "8" | "4" | "2" | "0"
    kube-sim.io/gpu-mode: "whole"                 # whole | mig | time-sliced | none
    nvidia.com/mig.strategy: "none"               # none | single | mixed
    kube-sim.io/nvlink-domain-size: "8"           # "8" (H100 NVSwitch), "4" (A100 dual island), "2" (L40S), "1" (L4 PCIe), "0" (CPU)
    kube-sim.io/hourly-cost-usd: "32.80"
```

**Standard Node Pool Hardware Reference**:
| `kube-sim.io/node-pool` | `cpu` | `memory` | `gpu.product` | `gpu.count` | `nvlink-domain-size` | Extended Resource Keys in `status.capacity` & `status.allocatable` | `hourly-cost-usd` |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `h100-whole` | `192` | `1536Gi` | `NVIDIA-H100-80GB` | `8` | `8` | `nvidia.com/gpu: "8"` | `"32.80"` |
| `a100-whole` | `128` | `1024Gi` | `NVIDIA-A100-80GB` | `8` | `4` | `nvidia.com/gpu: "8"` | `"19.20"` |
| `a100-mig` | `128` | `1024Gi` | `NVIDIA-A100-80GB` | `8` | `1` | Sum of slices in `mig-layout`: `nvidia.com/mig-1g.10gb`, `nvidia.com/mig-2g.20gb`, `nvidia.com/mig-3g.40gb`, `nvidia.com/mig-7g.80gb` | `"19.20"` |
| `l40s-whole` | `64` | `256Gi` | `NVIDIA-L40S-48GB` | `4` | `2` | `nvidia.com/gpu: "4"` | `"7.60"` |
| `l4-shared` | `32` | `128Gi` | `NVIDIA-L4-24GB` | `2` | `1` | `nvidia.com/gpu.shared: "8"` (`4` slices × `2` GPUs) | `"2.40"` |
| `cpu-standard` | `128` | `512Gi` | `NONE` | `0` | `0` | *(none)* | `"1.80"` |

> **CRITICAL K8S API NOTE FOR WP-A**: `POST /api/v1/nodes` ignores `.status`. Immediately after creating each Node, WP-A MUST call `PATCH /api/v1/nodes/{name}/status` (with concurrent async workers for speed at 5,000 nodes) setting `status.capacity`, `status.allocatable` (identical to `capacity`, with `pods: "110"`), and a `Ready=True` condition so `kube-scheduler` immediately registers allocatable extended resources.

### 3.4 Exact Kubernetes `Pod` Schema (in Namespace `kube-sim-workloads`)
```yaml
metadata:
  name: "wl-train-llama70b-01-0"
  namespace: "kube-sim-workloads"
  labels:
    kube-sim.io/workload-id: "wl-train-llama70b-01"
    kube-sim.io/workload-type: "pretraining"      # pretraining | finetuning | inference-realtime | inference-batch | notebook-interactive | cpu-preprocess
    kube-sim.io/priority-class: "high"            # critical | high | normal | spot-opportunistic
    kube-sim.io/gang-id: "gang-llama70b-01"       # Optional: set on multi-pod all-or-nothing gang workloads
    kube-sim.io/gang-size: "4"                    # Optional: total pods required in gang
  annotations:
    kube-sim.io/util-profile: "compute-bound"     # compute-bound | bursty-inference | idle-hoarder | cpu-bottlenecked | vram-heavy | cpu-etl
    kube-sim.io/gpu-indices: "0,1,4,5"            # Optional: explicit slot indices on node (used to seed post-churn non-contiguous NVLink splits)
    kube-sim.io/nvlink-contiguous: "true"         # Optional: "true" when pod requires contiguous single-NVLink-domain GPUs
    kube-sim.io/target-gpu-sku: "NVIDIA-H100-80GB" # Optional: mirrors nodeSelector GPU product if constrained
```

**Seeding Strategy for Speed + 100% Real `kube-scheduler` Behavior**:
1. **Baseline Running Fleet**: Background already-running workloads may set `spec.nodeName` directly during bulk async creation so 5,000 nodes + 8,000 pods seed in `< 10s` with exact post-churn holes (e.g., leaving `1–2` free GPUs on many H100/A100 nodes, or `2+2` across dual NVLink domains, or CPU-heavy pods on L40S nodes leaving GPUs stranded). `kwok` automatically transitions bound pods to `Running`, and `kube-scheduler` tracks their consumed resources in `NodeInfo`.
2. **Incoming Scheduled & Unschedulable Workloads**: Submit **without `spec.nodeName`** and **without `schedulingGates`** so the live `kube-scheduler` evaluates them, schedules those that fit, and stamps real `PodScheduled=False` (`reason: Unschedulable`, `message: "0/500 nodes are available: ..."`) on those blocked by GPU fragmentation, CPU/RAM stranding, MIG profile mismatch, or rack/spine affinity!
3. **Gang-Held `Pending` Workloads**: Submit **without `spec.nodeName`** and **with** `spec.schedulingGates: [{"name": "kube-sim.io/gang-quorum"}]` when total cluster/spine free capacity cannot simultaneously satisfy all `gang-size` members (e.g. a `4 × 8-GPU` H100 gang when no spine has 4 completely empty H100 nodes), producing authentic Kubernetes `SchedulingGated` `Pending` pods.
4. **Sub-Node NVLink Contiguity Workloads**: For a pod requiring a contiguous 4-GPU NVLink island (`kube-sim.io/nvlink-contiguous: "true"`) where A100 nodes only have split `2+2` free GPUs across islands, use a node label/selector or resource gate (e.g. `nodeSelector: {"kube-sim.io/free-nvlink4-island": "true"}` set `"false"` on split nodes) so `kube-scheduler` authentically marks the pod `Unschedulable` while total free GPUs on those nodes is still `4`!

---

## 4. Backend Snapshot, Simulator & Diagnostics Contract (WP-B)

### 4.1 Core Responsibilities
1. **Live K8s Sync**: Connect to `KUBECONFIG` (env `KUBECONFIG`, fallback `<repo-root>/.kwok/clusters/kube-sim/kubeconfig`). If kubeconfig is missing or apiserver is down/restarting, do NOT crash—stay healthy on `:8765` with `clusterConnected: false` and retry every `2s`, immediately syncing once the KWOK cluster comes up.
2. **Deterministic GPU/MIG/Shared Slot Mapper**:
   - Build each node's `gpuLines` from its labels, `status.capacity`, and `kube-sim.io/mig-layout` (or `time-slice-replicas`).
   - Map `Running` pods bound to that node (`spec.nodeName == node.name`) sorted by `(creationTimestamp, name)`:
     - Honor `kube-sim.io/gpu-indices` first if valid and free; otherwise assign matching whole GPUs, MIG profile slices (`nvidia.com/mig-<profile>`), or `nvidia.com/gpu.shared` slots deterministically.
3. **1 Hz Vectorized NumPy Utilization Simulator**:
   - Advance simulated clock `t` every `1.0s` using vectorized NumPy arrays across all bound pods/lines so 5,000 nodes / 30,000 GPU lines compute in `< 5ms`:
     - `compute-bound`: GPU compute `88% ± 6%`, VRAM `85% ± 3%`, CPU `58% ± 8%` of pod CPU request.
     - `bursty-inference`: smooth wave + Poisson bursts (`18%–92%` GPU compute, `65% ± 4%` VRAM, `40% ± 15%` CPU).
     - `idle-hoarder`: GPU compute `2% ± 2%` (clamped `0–7%`), VRAM `18% ± 1%`, CPU `3%` — highlights wasted allocation!
     - `cpu-bottlenecked`: GPU compute oscillating `22%–44%`, VRAM `55%`, CPU `96% ± 3%` of pod CPU request.
     - `vram-heavy`: GPU compute `48% ± 6%`, VRAM `93% ± 2%`, CPU `35%`.
     - `cpu-etl`: `0` GPU, CPU `92% ± 5%` of pod CPU request, RAM `88% ± 4%` of pod RAM request.
4. **Root-Cause Failure Classifier (for `Unschedulable` & `Pending` Workloads)**:
   Classify each non-Running workload into a canonical `FailureCategory` using live K8s Pod conditions + live node inventory:
   - `"GANG_QUORUM_WAIT"`: Pod has `schedulingGates` (`reason == "SchedulingGated"`) or gang peers waiting for quorum.
   - `"SCHEDULER_QUEUE"`: `Pending` without `PodScheduled=False` condition yet (in active scheduler queue).
   - `"NVLINK_DOMAIN_SPLIT"`: `Unschedulable` pod has `kube-sim.io/nvlink-contiguous == "true"` and nodes of matching SKU exist with `freeWholeGpus >= gpuRequest`, but no contiguous single NVLink island has `>= gpuRequest` free slots.
   - `"STRANDED_BY_CPU"`: Matching-SKU nodes exist with `freeGpu >= gpuRequest`, all failing due to insufficient free CPU (`freeCpuCores < podCpuRequest`).
   - `"STRANDED_BY_RAM"`: Matching-SKU nodes exist with `freeGpu >= gpuRequest`, failing due to insufficient free RAM (`freeRamMiB < podRamRequest`).
   - `"MIG_PROFILE_MISMATCH"`: Pod requests `nvidia.com/mig-*` and `Unschedulable` because zero free slices of that exact MIG profile exist (even though other MIG slices or whole GPUs are free).
   - `"TOPOLOGY_RACK_MISMATCH"`: Cluster has enough matching nodes globally, but rack/spine affinity (`nodeSelector` / `podAffinity`) cannot be satisfied within a single rack/spine.
   - `"FRAGMENTED_GPU"`: Pod requests whole/shared GPUs (`>= 2` or SKU-constrained), cluster-wide free matching GPUs `>= totalGpuRequest`, yet zero individual nodes have `>= perPodGpuRequest` free GPUs!
   - `"INSUFFICIENT_TOTAL_GPU"`: Cluster-wide free matching GPUs `< totalGpuRequest`.

### 4.2 REST Endpoints (Port `8765`, CORS enabled for `*`)
- `GET /api/health` -> `HealthResponse`
- `GET /api/snapshot` -> `ClusterSnapshot` (enable FastAPI `GZipMiddleware(minimum_size=1000)`)
- `GET /api/scenarios` -> `ScenariosResponse`
- `POST /api/scenarios/{preset_id}/apply` -> Validates `preset_id in {"empty", "default-500", "fragmented-hotspot", "stress-2500", "stress-5000"}`, spawns `<repo-root>/scripts/seed.sh --preset <preset_id>` asynchronously if not already seeding, broadcasts `seeding_status` on WebSocket, and triggers a fresh `snapshot` broadcast when complete.
- `POST /api/nodes` with `{name, type}` creates a simulated node. `DELETE /api/nodes/{name}` removes a simulated node and its bound simulator pods. Both return a `ClusterSnapshot`.
- `GET /api/scenarios/export` returns a versioned JSON scenario with simulated nodes and workload pods. `POST /api/scenarios/import` restores a scenario and returns a `ClusterSnapshot`. The simulator recomputes utilization after restoring the topology.
- `GET /api/yaml/node/{node_name}`, `GET /api/yaml/pod/{pod_name}`, `GET /api/yaml/workload/{workload_id}` (all take `?include_managed_fields=false`) -> `YamlManifestResponse { kind: "Node"|"Pod"|"Workload", name, namespace|null, yaml, highlights[] }`. Node/Pod return the raw K8s manifest (`managedFields` stripped by default). Workload returns multi-doc YAML containing only real K8s manifests: any resolved `ownerReferences` controllers (e.g., `Deployment`, `ReplicaSet`, `Job`) followed by every constituent `Pod`. `highlights` lists present sections (`spec.taints`, `spec.tolerations`, `spec.affinity`, `status.allocatable`, ...) so the UI can offer jump links. `WorkloadItem.pods` is uncapped (every pod of the workload). 404 on unknown IDs.
- `GET /api/diagnose/{workload_id}` -> `WorkloadDiagnosis` (evaluates every node in the cluster against one representative pod of `workload_id` + gang/rack requirements so UI Click-to-Highlight X-Ray renders exact per-node rejection codes across all 500–5,000 nodes).

### 4.3 WebSocket Protocol (`WS /ws/stream`)
- Immediately upon connection, server sends one `SnapshotWsMessage` (`{ "type": "snapshot", "snapshot": ClusterSnapshot }`).
- Whenever K8s `Nodes` or `Pods` change structurally (debounced at `500ms`), server sends an updated `SnapshotWsMessage`.
- Every `1000ms`, server sends a lightweight `TickWsMessage` (`{ "type": "tick", ... }`) containing updated `ClusterMetrics` and compact per-node live utilization tuples so 5,000 nodes stream smoothly at `< 350 KB/s` uncompressed without resending static labels/pods every second.

---

## 5. Exact Wire Schema (TypeScript & JSON Reference)

Both WP-B (Python Pydantic/JSON output) and WP-C (TypeScript interfaces in `ui/src/types/cluster.ts`) MUST conform strictly to these field names and types:

```typescript
export type GpuMode = "whole" | "mig" | "time-sliced" | "none";
export type WorkloadPhase = "Running" | "Pending" | "Unschedulable";

export type FailureCategory =
  | "NONE"
  | "FRAGMENTED_GPU"
  | "NVLINK_DOMAIN_SPLIT"
  | "STRANDED_BY_CPU"
  | "STRANDED_BY_RAM"
  | "MIG_PROFILE_MISMATCH"
  | "TOPOLOGY_RACK_MISMATCH"
  | "INSUFFICIENT_TOTAL_GPU"
  | "GANG_QUORUM_WAIT"
  | "SCHEDULER_QUEUE";

export type NodeFitCode =
  | "FIT"
  | "CPU_ONLY_NODE"
  | "WRONG_GPU_SKU"
  | "MIG_MODE_MISMATCH"
  | "INSUFFICIENT_FREE_GPU"
  | "NVLINK_DOMAIN_SPLIT"
  | "STRANDED_BY_CPU"
  | "STRANDED_BY_RAM"
  | "TOPOLOGY_MISMATCH";

export interface GpuLine {
  lineId: string;              // e.g. "gpu-0", "gpu-0/mig-0", "gpu-1/slice-2"
  physicalGpuIndex: number;    // 0 .. physicalGpuCount - 1
  nvlinkDomainId: number;      // e.g. 0 or 1 on dual-island 8-GPU node
  profile: string;             // "whole" | "1g.10gb" | "2g.20gb" | "3g.40gb" | "7g.80gb" | "shared-1/4"
  gpuEquivalent: number;       // 1.0, 0.4286, 0.2857, 0.1429, 0.25, etc.
  vramCapacityMiB: number;     // e.g. 81920, 40960, 10240, 6144
  allocated: boolean;
  podName: string | null;
  workloadId: string | null;
  workloadType: string | null;
  utilProfile: string | null;
  computeUtilPct: number;      // 0..100
  vramAllocatedMiB: number;    // vramCapacityMiB if allocated else 0
  vramUtilPct: number;         // 0..100
}

export interface NodeSnapshot {
  name: string;
  spine: string;
  rack: string;
  zone: string;
  nodePool: string;
  networkTier: string;
  gpuProduct: string;
  gpuMode: GpuMode;
  migStrategy: string;
  physicalGpuCount: number;
  nvlinkDomainSize: number;
  hourlyCostUsd: number;
  ready: boolean;

  // Host CPU Line
  cpuCapacityCores: number;
  cpuAllocatedCores: number;
  cpuUtilPct: number;          // 0..100 of cpuCapacityCores

  // Host RAM Line
  ramCapacityMiB: number;
  ramAllocatedMiB: number;
  ramUtilPct: number;          // 0..100 of ramCapacityMiB

  // Per-GPU / MIG / Time-Sliced Lines
  gpuLines: GpuLine[];

  // Fast Summary Fields for 5,000-node Canvas & Filtering
  totalGpuEquivalents: number;
  allocatedGpuEquivalents: number;
  freeGpuEquivalents: number;
  freeWholeGpus: number;
  avgGpuComputeUtilPct: number; // 0..100 across total node GPU capacity (0 if CPU node)
  avgGpuVramUtilPct: number;    // 0..100 across total node GPU VRAM capacity
  isFragmented: boolean;
  isStrandedByCpuOrRam: boolean;
  isIdleHoarded: boolean;
  podCount: number;
}

export interface WorkloadPodSummary {
  name: string;
  phase: WorkloadPhase;
  nodeName: string | null;
  schedulerMessage: string | null;
}

export interface WorkloadItem {
  workloadId: string;
  workloadType: string;
  priorityClass: string;
  utilProfile: string;
  phase: WorkloadPhase;         // "Unschedulable" if any pod Unschedulable, else "Pending" if any Pending, else "Running"
  failureCategory: FailureCategory;
  schedulerMessage: string | null;

  // Gang / Replica Metadata
  isGang: boolean;
  gangId: string | null;
  totalPods: number;
  runningPods: number;
  pendingPods: number;
  unschedulablePods: number;

  // Per-Pod Resource Request
  perPodGpuRequest: number;     // count of requested GPU / MIG / shared units per pod
  gpuResourceName: string;      // "nvidia.com/gpu" | "nvidia.com/mig-3g.40gb" | "nvidia.com/gpu.shared" | "none"
  targetGpuSku: string | null;  // e.g. "NVIDIA-H100-80GB" or null if any SKU
  nvlinkContiguous: boolean;
  requiredSpine: string | null;
  requiredRackTopology: boolean; // true if podAffinity/nodeSelector requires single-rack placement
  perPodCpuCores: number;
  perPodRamMiB: number;
  createdAtEpochMs: number;

  pods: WorkloadPodSummary[];   // Capped at first 16 pods in wire payload if totalPods > 16
}

export interface SkuBreakdown {
  gpuProduct: string;
  nodeCount: number;
  totalGpus: number;
  allocatedGpus: number;
  freeGpus: number;
  computeUtilPct: number;
  fragmentedGpus: number;
  strandedGpus: number;
}

export interface ClusterMetrics {
  nodeCount: number;
  gpuNodeCount: number;
  cpuOnlyNodeCount: number;

  totalGpuEquivalents: number;
  allocatedGpuEquivalents: number;
  freeGpuEquivalents: number;

  gpuAllocationPct: number;        // 0..100 (A_gpu)
  gpuComputeUtilPct: number;       // 0..100 (U_gpu across total cluster GPU capacity)
  gpuVramUtilPct: number;          // 0..100
  idleAllocatedWastePct: number;   // max(0, gpuAllocationPct - gpuComputeUtilPct)

  cpuAllocationPct: number;        // 0..100
  cpuUtilPct: number;              // 0..100
  ramAllocationPct: number;        // 0..100
  ramUtilPct: number;              // 0..100

  // Fragmentation & Stranding Math
  expectedFragmentedGpus: number;  // F_expected (GPU-equivalents)
  fragmentationIndexPct: number;   // Phi * 100 (0..100% of free GPUs fragmented)
  strandedGpus: number;            // Free GPUs on nodes with <4 free vCPU or <16 GiB free RAM
  idleHoardedGpus: number;         // Allocated GPUs running at <15% compute util
  effectiveGoodputScore: number;   // 0..100 composite cluster effectiveness score
  totalHourlyCostUsd: number;

  // Workload Queue Counts
  runningPods: number;
  pendingPods: number;
  unschedulablePods: number;
  unschedulableByCategory: Record<string, number>;
  skuBreakdown: SkuBreakdown[];
}

export interface ClusterSnapshot {
  seq: number;
  timestampMs: number;
  clusterConnected: boolean;
  activePreset: string | null;
  seedingInProgress: boolean;
  metrics: ClusterMetrics;
  nodes: NodeSnapshot[];           // Sorted deterministically by (spine, rack, name)
  workloads: WorkloadItem[];       // Sorted: Unschedulable first, Pending second, Running third
}

// Compact 1 Hz WebSocket Tick Tuple:
// [nodeName, cpuUtilPct, ramUtilPct, gpuLineComputePcts[], gpuLineVramPcts[]]
export type NodeUtilTuple = [string, number, number, number[], number[]];

export type ServerWsMessage =
  | {
      type: "snapshot";
      snapshot: ClusterSnapshot;
    }
  | {
      type: "tick";
      seq: number;
      timestampMs: number;
      clusterConnected: boolean;
      activePreset: string | null;
      seedingInProgress: boolean;
      metrics: ClusterMetrics;
      nodeUtils: NodeUtilTuple[];
    }
  | {
      type: "seeding_status";
      seedingInProgress: boolean;
      presetId: string | null;
      message: string;
    };

export interface ScenarioPresetInfo {
  presetId: string;
  title: string;
  nodeCount: number;
  description: string;
}

export interface ScenariosResponse {
  presets: ScenarioPresetInfo[];
  activePreset: string | null;
  seedingInProgress: boolean;
  lastSeedError: string | null;
}

export interface HealthResponse {
  status: "ok";
  clusterConnected: boolean;
  activePreset: string | null;
  seedingInProgress: boolean;
  nodeCount: number;
  podCount: number;
  serverTimeMs: number;
}

export interface NodeFitEvaluation {
  nodeName: string;
  spine: string;
  rack: string;
  fit: boolean;
  code: NodeFitCode;
  detail: string;                  // Concise human-readable reason, e.g. "2/8 free H100 GPUs (needs 8)"
}

export interface WorkloadDiagnosis {
  workloadId: string;
  failureCategory: FailureCategory;
  headline: string;                // Summary explanation of why the workload cannot schedule
  fitNodeCount: number;
  rejectedByCode: Record<string, number>;
  nodeEvaluations: NodeFitEvaluation[];
}
```

---

## 6. High-Scale Web Visualizer Requirements (WP-C)

1. **Vite Dev & Proxy Config (`ui/vite.config.ts`)**:
   - Bind host `127.0.0.1`, port `5173`, `strictPort: true`.
   - Proxy `/api` to `http://127.0.0.1:8765` and `/ws` to `ws://127.0.0.1:8765` (`ws: true`).
2. **Smooth 500–5,000 Node Rendering Architecture**:
   - Store nodes in an array + `Map<string, number>` index so incoming 1 Hz `tick` `NodeUtilTuple[]` updates mutate/patch utilization values in `O(N)` (`< 3ms` at 5,000 nodes) without recreating 5,000 heavy subtrees unless visible in the virtual viewport.
   - **Tier 1 — Spine & Rack Topology `<canvas>` Overview**:
     - Renders all 500–5,000 nodes simultaneously grouped by `spine` -> `rack` tiles on an HTML5 `<canvas>` (`devicePixelRatio`-aware).
     - Color-mode toggle: `Util vs Alloc`, `Fragmentation & Stranding`, `GPU SKU`, and automatic `X-Ray Fit` mode when a Pending/Unschedulable workload is selected.
     - Clicking a Spine or Rack filters/scrolls the Node Inspector Grid; hover shows instant tooltip for the hovered node/rack.
   - **Tier 2 — Virtualized Crisp Node Inspector Grid (`@tanstack/react-virtual`)**:
     - Multi-column responsive virtualized row list rendering only visible Node Cards (~24–36 cards in DOM at any scroll position).
     - Search + Filter pills: `All`, `Fragmented`, `CPU/RAM Stranded`, `Idle Hoarders`, `MIG`, `Time-Sliced`, SKU dropdown, Spine/Rack breadcrumb.
     - **Inside Every Node Card**:
       - Header: Node name, GPU SKU pill, Spine/Rack tag, NVLink topology badge (e.g. `NVSwitch x8` or `Dual 4-GPU NVLink`), and X-Ray rejection banner when active.
       - **GPU / MIG Lines**: Render **each `GpuLine`** (grouped visually by `nvlinkDomainId` or physical GPU for MIG/shared) with a clear **Allocated vs. Utilized** dual indicator:
         - Unallocated line: Crisp dashed/muted free slot showing profile (`80GB`, `3g.40gb`, `1g.10gb`) — highlighted amber if fragmented/stranded!
         - Allocated line: Solid allocation frame + workload/profile label + inner live **Compute %** bar and **VRAM %** sub-bar (highlighting low-compute `idle-hoarder` lines in warning rose/amber vs healthy high-compute lines in emerald/cyan).
       - **CPU Line & Host RAM Line**: Dedicated `CPU` and `RAM` rows at the bottom of every Node Card showing Capacity (`192c` / `1536G`), Allocated marker/bar (`60/64c`), and live Utilization fill (`91%`), turning red when CPU/RAM exhaustion strands free GPUs on that node.
3. **Workload Queue & Click-to-Highlight X-Ray Panel**:
   - Displays `Unschedulable`, `Pending (Gang / Queue)`, and `Running` tabs with failure category breakdown pills (`FRAGMENTED_GPU`, `STRANDED_BY_CPU`, `MIG_PROFILE_MISMATCH`, `NVLINK_DOMAIN_SPLIT`, `TOPOLOGY_RACK_MISMATCH`, `GANG_QUORUM_WAIT`).
   - Clicking any workload calls `GET /api/diagnose/{workloadId}` and activates **X-Ray Mode** across both the `<canvas>` Topology Map and the Virtualized Node Cards, coloring every node by its `NodeFitCode` (`FIT` emerald, `INSUFFICIENT_FREE_GPU` amber, `STRANDED_BY_CPU`/`STRANDED_BY_RAM` rose, `NVLINK_DOMAIN_SPLIT` violet, `MIG_MODE_MISMATCH` orange, `WRONG_GPU_SKU`/`CPU_ONLY_NODE` dimmed slate) and showing the node's exact `detail` reason right on the card!
   - The scenario dropdown applies presets with live seeding progress. Node controls add and remove simulated nodes, and Save and Load round-trip the current scenario as a JSON file.
