# `kube-sim` — Docker KWOK (`v0.8.0`) & Pluggable Real Scheduling Strategies Plan

This document specifies the end-to-end architecture and implementation plan for cutting `kube-sim` over to **Docker-based KWOK `v0.8.0` (Kubernetes `v1.36.1`)** and **pluggable, real Kubernetes scheduling strategies**—starting with **Kubernetes Native Gang Scheduling (`scheduling.k8s.io/v1alpha2` Workload & PodGroup APIs)** and **Kueue (`v0.18.1` + Topology-Aware Scheduling)**, while laying down a clean driver abstraction so future schedulers (`scheduler-plugins` Coscheduling, Volcano, NVIDIA KAI Scheduler, Apache YuniKorn, or `MostAllocated` bin-packing vs `LeastAllocated` spread profiles) drop in without re-architecting the seeder, backend, or UI.

---

## 0. Open Product & Technical Decisions (For User Confirmation)

Before parallel implementation starts, please confirm your preferences on these choices (recommended defaults marked):

1. **Default Scheduling Strategy on Startup & Seed**
   - **(Recommended)** Default to **`kueue`** (or **`k8s-native`**) when seeding presets, while exposing all three initial strategies in the UI header selector:
     - `k8s-native` — Kubernetes `v1.36` Native Workload-Aware / Gang Scheduling (`scheduling.k8s.io/v1alpha2`)
     - `kueue` — Kueue `v0.18.1` (`ClusterQueue` + `ResourceFlavor` + `Topology` TAS + `Job`/`JobSet`)
     - `raw` — Default `kube-scheduler` without gang/queue admission (shows classic partial-allocation deadlocks side-by-side!)
   - *Question*: Which strategy should be the default when `make seed` / UI starts (`k8s-native` vs `kueue`)?

2. **Scheduler Node-Scoring Profile (`LeastAllocated` Spread vs `MostAllocated` Bin-Packing)**
   - A single `kube-scheduler` container in K8s `v1.36.1` can register **two named scheduler profiles** (`default-scheduler` using `LeastAllocated` spread and `binpack-scheduler` using `MostAllocated` bin-packing) inside one `KubeSchedulerConfiguration` with **zero extra containers and zero cluster restarts**.
   - *Question*: Should we include the `Scoring: Spread | Bin-Pack` toggle in this phase (since it's nearly free and directly changes GPU fragmentation!), or defer scoring profiles to Phase 2.1?

3. **Kueue Queue Topology (`Single Fleet Queue` vs `Multi-Team Cohort with Borrowing & Preemption`)**
   - **Option A (Recommended — Multi-Queue Cohort)**: Seed 3 `ClusterQueue`s in cohort `"gpu-fleet"` (`cq-training`, `cq-inference`, `cq-opportunistic`) mapped to matching `LocalQueue`s in `kube-sim-workloads`, with `withinClusterQueue: LowerPriority` and `reclaimWithinCohort: Any` enabled so users can watch real Kueue **cohort borrowing and priority preemption** live.
   - **Option B (Simpler — Single ClusterQueue)**: Seed a single `cq-default` / `lq-default` where all Kueue jobs compete strictly by `PriorityClass` against cluster hardware quotas.
   - *Question*: Prefer Option A (3-queue cohort with borrowing/preemption) or Option B (single queue)?

4. **Interactive Unblocking Actions in the UI**
   - Adding nodes (`POST /api/nodes`) already exists; once fake `schedulingGates` are removed, adding H100 nodes will **automatically unblock** real `k8s-native` `PodGroup`s and `kueue` `Workload`s!
   - *Question*: Should we also add a **"Terminate / Evict Workload"** button (`DELETE /api/workloads/{workload_id}`) on Running/Idle-Hoarder workloads in the UI so users can kill an idle GPU hoarder and watch `k8s-native` vs `kueue` immediately schedule a queued gang into the freed slots? (Strongly recommended.)

5. **Optional `kueueviz` Addon Container**
   - `kwokctl v0.8.0` supports `--enable=kueueviz` (`registry.k8s.io/kueue/kueueviz-frontend:v0.18.1` + backend).
   - *Question*: Keep `kueueviz` disabled by default (since `kube-sim` provides its own unified UI) with an opt-in `ENABLE_KUEUEVIZ=1` flag in `scripts/cluster.sh`, or enable it by default?

---

## 1. Verified Environment & Upstream Ground Truth

All versions, flags, and API versions below were verified directly against this host and `./bin/kwokctl v0.8.0`:

### 1.1 Local Host Docker Environment
- **OS / Hardware**: Debian GNU/Linux 12 (`bookworm`), `linux/amd64`, 12 vCPUs, 62.6 GiB RAM.
- **Docker**: Docker Engine `29.10.1` (`overlay2`, `cgroup v2`, `docker compose v5.8.1`), daemon active on `/var/run/docker.sock`.
- **Agent Execution Note**: Commands invoking `docker` or `kwokctl --runtime=docker` require access to `/var/run/docker.sock` (run with `BypassSandbox: true` in agent tool calls).

### 1.2 `kwokctl v0.8.0` Bundled Component Matrix (`./bin/kwokctl config view`)
| Component | `--enable` Name | Default Image / Version in `kwokctl v0.8.0` | Role in `kube-sim` |
| :--- | :--- | :--- | :--- |
| `etcd` | *(core)* | `registry.k8s.io/etcd:3.6.10-0` | Control-plane store (`8Gi` backend quota) |
| `kube-apiserver` | *(core)* | `registry.k8s.io/kube-apiserver:v1.36.1` | K8s `1.36.1` API server (`GenericWorkload` + `v1alpha2`) |
| `kube-controller-manager` | *(core)* | `registry.k8s.io/kube-controller-manager:v1.36.1` | Reconciles `Deployment`, `ReplicaSet`, `Job`, `WorkloadWithJob` |
| `kube-scheduler` | *(core)* | `registry.k8s.io/kube-scheduler:v1.36.1` | Native `PodGroup` gang scheduling + Spread/Binpack profiles |
| `kwok-controller` | *(core)* | `registry.k8s.io/kwok/kwok:v0.8.0` | Simulates `Node` heartbeats & transitions bound `Pod`s to `Running` |
| **Kueue** | `kueue` | `registry.k8s.io/kueue/kueue:v0.18.1` | Quota, Cohort borrowing, Preemption, Topology-Aware Scheduling (TAS) |
| **JobSet** | `jobset` | `registry.k8s.io/jobset/jobset:v0.12.0` | Multi-group distributed training CRDs (`jobset.x-k8s.io/v1alpha2`) |
| **LeaderWorkerSet** | `lws` | `registry.k8s.io/lws/lws:v0.9.0` | Multi-node inference (`leaderworkerset.x-k8s.io/v1`, optional) |
| **Scheduler Plugins** | `scheduler-plugins` | `registry.k8s.io/scheduler-plugins/kube-scheduler:v0.34.7` | Future strategy profile (`Coscheduling` / `CapacityScheduling`) |
| **Descheduler** | `descheduler` | `registry.k8s.io/descheduler/descheduler:v0.36.0` | Future defragmentation experiments |

### 1.3 Critical `--runtime=docker` Kubeconfig Trap (Must Fix During Cutover!)
Verified via `kwokctl create cluster --runtime=docker --dry-run`:
- In `--runtime=docker`, `kwokctl` writes **two distinct kubeconfig files** inside `.kwok/clusters/kube-sim/`:
  1. `.kwok/clusters/kube-sim/kubeconfig` — **Internal container kubeconfig** (`server: https://kwok-kube-sim-kube-apiserver:6443`, `/etc/kubernetes/pki/...`). `kwokctl` **bind-mounts this exact file** (`:/root/.kube/config:ro`) into `kube-controller-manager`, `kube-scheduler`, `kwok-controller`, `kueue`, and `jobset`!
  2. `.kwok/clusters/kube-sim/kubeconfig.yaml` — **Host kubeconfig** (`server: https://127.0.0.1:<port>`, host `.kwok/clusters/kube-sim/pki/...` paths).
- **Bug in Legacy `scripts/cluster.sh`**: `sync_kubeconfig()` currently executes `kwokctl get kubeconfig --name kube-sim > .kwok/clusters/kube-sim/kubeconfig`. Under `--runtime=docker`, overwriting `clusters/kube-sim/kubeconfig` **corrupts the bind-mounted kubeconfig inside every control-plane container**!
- **Canonical Rule**:
  - **NEVER overwrite `.kwok/clusters/kube-sim/kubeconfig`**.
  - Update `DEFAULT_KUBECONFIG_PATH` in `scripts/cluster.sh`, `scripts/seed.sh`, `scripts/seeder/kube_sim_seeder/cli.py`, and `backend/app/config.py` to `.kwok/clusters/kube-sim/kubeconfig.yaml` (with fallback check if `KUBECONFIG` env var is set).

### 1.4 Critical API Version Facts (`K8s v1.36.1` & `Kueue v0.18.1`)
1. **Kubernetes `v1.36.1` Native Gang Scheduling uses `scheduling.k8s.io/v1alpha2` (NOT `v1alpha1`!)**:
   - In K8s `1.35`, the initial alpha used `scheduling.k8s.io/v1alpha1` with `Pod.spec.workloadRef`.
   - In K8s **`1.36.1`** (shipped by `kwokctl v0.8.0`), `v1alpha1` was **removed and replaced by `scheduling.k8s.io/v1alpha2`**, decoupling static `Workload` templates (`podGroupTemplates`) from runtime `PodGroup` objects (`schedulingPolicy: { gang: { minCount: N } }`) and linking Pods via `Pod.spec.schedulingGroup.podGroupName`.
   - Required control-plane flags on `v1.36.1`:
     - `kube-apiserver`: `--runtime-config=scheduling.k8s.io/v1alpha2=true` and `--feature-gates=GenericWorkload=true,GangScheduling=true,WorkloadWithJob=true`
     - `kube-controller-manager`: `--feature-gates=GenericWorkload=true,WorkloadWithJob=true`
     - `kube-scheduler`: `--feature-gates=GenericWorkload=true,GangScheduling=true`
2. **Kueue `v0.18.1` uses `kueue.x-k8s.io/v1beta2` (NOT `v1beta1`!)**:
   - `ClusterQueue`, `LocalQueue`, `ResourceFlavor`, `Topology`, `Workload`, and `WorkloadPriorityClass` all use `apiVersion: kueue.x-k8s.io/v1beta2`.

---

## 2. Pluggable Scheduling Strategy Architecture

### 2.1 Two-Layer Abstraction: `ClusterProfile` vs `SchedulingStrategy`

A key architectural insight is separating **control-plane binary topology (`ClusterProfile`)** from **workload & policy orchestration (`SchedulingStrategy`)**:

```mermaid
flowchart TD
    UI["UI Strategy & Preset Controls<br/>(preset_id + strategy_id + scoring_profile)"]
    API["Backend State Manager<br/>POST /api/scenarios/{preset}/apply?strategy=..."]
    ProfCheck{"Does target strategy require<br/>different ClusterProfile?"}
    FastSeed["Fast Hot-Switch (~3-6s)<br/>scripts/seed.sh --preset P --strategy S<br/>(No cluster restart!)"]
    Recluster["Profile Switch (~20-35s)<br/>scripts/cluster.sh ensure --profile X<br/>then scripts/seed.sh ..."]

    subgraph DefaultCluster["ClusterProfile: 'default' (Single Docker KWOK v1.36.1 Cluster)"]
        APISrv["kube-apiserver v1.36.1<br/>GenericWorkload + v1alpha2"]
        KCM["kube-controller-manager v1.36.1<br/>Job / Deployment / WorkloadWithJob"]
        Sched["kube-scheduler v1.36.1<br/>Profiles: default-scheduler (Spread)<br/>& binpack-scheduler (MostAllocated)<br/>+ Native GangScheduling"]
        Kueue["kueue v0.18.1<br/>manageJobsWithoutQueueName=false"]
        JobSet["jobset v0.12.0"]
    end

    subgraph AltClusters["Future ClusterProfiles (Only when scheduler binary is replaced)"]
        SP["ClusterProfile: 'scheduler-plugins'<br/>(--enable=scheduler-plugins Coscheduling)"]
        Volcano["ClusterProfile: 'volcano'<br/>(volcano-scheduler + PodGroup CRD)"]
        KAI["ClusterProfile: 'kai'<br/>(NVIDIA KAI Scheduler)"]
    end

    UI --> API --> ProfCheck
    ProfCheck -- "No (raw / k8s-native / kueue)" --> FastSeed --> DefaultCluster
    ProfCheck -- "Yes (e.g. scheduler-plugins / volcano / kai)" --> Recluster --> AltClusters
```

#### Why `raw`, `k8s-native`, and `kueue` Coexist Peacefully in One Cluster (`ClusterProfile = "default"`)
1. **Kueue Isolation**: In Kueue `v0.18.1`, `manageJobsWithoutQueueName` defaults to **`false`**. Kueue **completely ignores** any `Job`, `JobSet`, `Deployment`, or `Pod` that does not carry `metadata.labels["kueue.x-k8s.io/queue-name"]`. Furthermore, during `seed.sh --strategy k8s-native` or `raw`, the seeder wipes any leftover Kueue `LocalQueue`/`ClusterQueue`/`Workload` objects so zero background quota webhooks interfere.
2. **K8s Native Gang Isolation**: `kube-scheduler`'s `GangScheduling` plugin only activates for Pods carrying `spec.schedulingGroup.podGroupName` pointing to a `scheduling.k8s.io/v1alpha2` `PodGroup`. Pods without `schedulingGroup` (used in `raw` and `kueue` modes) go through standard per-pod scheduling.
3. **Result**: Switching between `raw`, `k8s-native`, and `kueue` (and between `spread` and `binpack` scheduler names) is **100% workload/CRD-level**—zero Docker container restarts, completing in **3–6 seconds** during `seed.sh`!
4. **Future Extensibility**: When a future strategy *does* replace `kube-scheduler` (e.g., `scheduler-plugins` `Coscheduling`, where `kwokctl --enable=scheduler-plugins` swaps out the `kube-scheduler` image), its driver declares `cluster_profile = "scheduler-plugins"`. Backend checks the active cluster profile annotation and invokes `./scripts/cluster.sh up --profile <profile>` automatically only when needed.

### 2.2 Strategy Registry Contract

| `strategy_id` | Display Name | `cluster_profile` | Gang / Queue Mechanism | Workload Objects Emitted | Phase |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `k8s-native` | **K8s Native Gang (`v1.36`)** | `default` | `scheduling.k8s.io/v1alpha2` `Workload` + `PodGroup` (`gang.minCount`) in `kube-scheduler` | `PriorityClass`, `Deployment` (services), `batch/v1 Job` + `Workload` + `PodGroup` (batch/training) | **Now** |
| `kueue` | **Kueue (`v0.18` + TAS)** | `default` | `ClusterQueue` + `ResourceFlavor` + `Topology` (TAS) + `LocalQueue` + `kueue.x-k8s.io/v1beta2 Workload` | `PriorityClass`, `Topology`, `ResourceFlavor`, `ClusterQueue`, `LocalQueue`, `Deployment`, `batch/v1 Job` & `JobSet` | **Now** |
| `raw` | **Standard `kube-scheduler` (No Gang)** | `default` | Standard per-pod `PrioritySort` + `NodeResourcesFit` (illustrates partial gang deadlocks!) | `PriorityClass`, `Deployment`, `batch/v1 Job` (no `PodGroup`, no `queue-name`) | **Now** |
| `coscheduling` | **Scheduler-Plugins Coscheduling** | `scheduler-plugins` | `scheduling.x-k8s.io/v1alpha1 PodGroup` (`Coscheduling` plugin) | `Job` + `scheduling.x-k8s.io/v1alpha1 PodGroup` | Future |
| `volcano` | **Volcano Batch Scheduler** | `volcano` | `scheduling.volcano.sh/v1beta1 PodGroup` + `Queue` | `Job` / Volcano `Job` + `PodGroup` | Future |
| `kai` | **NVIDIA KAI Scheduler** | `kai` | KAI `PodGroup` + `Queue` + fractional/topology GPU | `Job` + KAI `PodGroup` | Future |

---

## 3. Control-Plane & Infrastructure Specification (`infra/` & `scripts/`)

### 3.1 `infra/kwok/kwokctl-config.yaml` (Unified Docker KWOK `v0.8.0` Config)
Replace legacy `runtimes: [binary]` with Docker runtime, high-throughput QPS tuning, `kueue` + `jobset` enabled, and K8s `1.36.1` `GenericWorkload` + `GangScheduling` + `WorkloadWithJob` flags:

```yaml
apiVersion: config.kwok.x-k8s.io/v1alpha1
kind: KwokctlConfiguration
options:
  bindAddress: 127.0.0.1
  kubeVersion: v1.36.1
  disableQPSLimits: true
  quietPull: true
  etcdQuotaBackendSize: 8Gi
  runtimes:
    - docker
  enable:
    - kueue
    - jobset
  kubeRuntimeConfig: "scheduling.k8s.io/v1alpha2=true"
  kubeFeatureGates: "GenericWorkload=true,GangScheduling=true,WorkloadWithJob=true"
  kubeSchedulerConfig: ./infra/kwok/kube-scheduler-config.yaml
componentsPatches:
  - name: kube-apiserver
    extraArgs:
      - key: max-requests-inflight
        value: "1600"
      - key: max-mutating-requests-inflight
        value: "800"
  - name: kube-controller-manager
    extraArgs:
      - key: kube-api-qps
        value: "500"
      - key: kube-api-burst
        value: "1000"
  - name: kube-scheduler
    extraArgs:
      - key: kube-api-qps
        value: "500"
      - key: kube-api-burst
        value: "1000"
---
apiVersion: config.kwok.x-k8s.io/v1alpha1
kind: KwokConfiguration
options:
  cidr: 10.0.0.0/16
  nodeStatusUpdateFrequencyMilliseconds: 10000
  nodeLeaseDurationSeconds: 40
  nodeLeaseParallelism: 16
  nodePlayStageParallelism: 16
  podPlayStageParallelism: 32
  podsOnNodeSyncParallelism: 8
```

> **Implementation Verification Note on `kubeSchedulerConfig` in Docker Runtime**: Verify during WP-1 implementation that `kwokctl create cluster --runtime=docker` bind-mounts `kubeSchedulerConfig` into the `kube-scheduler` container cleanly alongside `--feature-gates=GenericWorkload=true,GangScheduling=true`. If `kwokctl` requires an extra volume mount in `componentsPatches` for `kube-scheduler`, mount `${REPO_ROOT}/infra/kwok/kube-scheduler-config.yaml:/etc/kubernetes/kube-scheduler-config.yaml:ro` via `componentsPatches[name=kube-scheduler].extraVolumes`.

### 3.2 Dual-Profile `infra/kwok/kube-scheduler-config.yaml` (`Spread` + `Binpack`)
```yaml
apiVersion: kubescheduler.config.k8s.io/v1
kind: KubeSchedulerConfiguration
clientConnection:
  kubeconfig: /root/.kube/config
  qps: 500
  burst: 1000
profiles:
  - schedulerName: default-scheduler
    pluginConfig:
      - name: NodeResourcesFit
        args:
          scoringStrategy:
            type: LeastAllocated
  - schedulerName: binpack-scheduler
    pluginConfig:
      - name: NodeResourcesFit
        args:
          scoringStrategy:
            type: MostAllocated
```

### 3.3 `scripts/cluster.sh` Updates
- Switch `--runtime=binary` to `--runtime=docker` (remove `--kwok-controller-binary`).
- Support `--profile <default|scheduler-plugins>` (defaults to `default`), recording active profile in `.kwok/clusters/kube-sim/active-profile`.
- **Fix Kubeconfig Handling**: Never write to `.kwok/clusters/kube-sim/kubeconfig`! Use `.kwok/clusters/kube-sim/kubeconfig.yaml` (or write `kwokctl get kubeconfig --name kube-sim > "${CLUSTER_DIR}/kubeconfig.host.yaml"`) as the canonical host kubeconfig, and wait for:
  1. `kube-apiserver` `/readyz`
  2. `kueue-controller-manager` webhook readiness (verify `ClusterQueue` CRD & webhook endpoint responds before returning from `cluster.sh up` so an immediate `seed.sh --strategy kueue` never hits `connection refused` on `kueue-webhook-service`!).
  3. Standard cluster-scoped `PriorityClass` objects (`kube-sim-critical` = `1000`, `kube-sim-high` = `500`, `kube-sim-normal` = `100`, `kube-sim-spot` = `10`).

---

## 4. Concrete Strategy Schemas & Seeder Design (`scripts/seeder/`)

### 4.1 Pluggable Python `StrategyDriver` Interface
Create `scripts/seeder/kube_sim_seeder/strategies/`:
```python
class SchedulingStrategyDriver(Protocol):
    strategy_id: str          # "k8s-native" | "kueue" | "raw"
    required_profile: str     # "default"

    async def cleanup_strategy_objects(self, client: AsyncK8sClient, namespace: str) -> None: ...
    async def setup_cluster_objects(
        self, client: AsyncK8sClient, plan: ScenarioPlan, namespace: str
    ) -> None: ...
    async def submit_workloads(
        self, client: AsyncK8sClient, plan: ScenarioPlan, namespace: str, scoring: str
    ) -> SeedReconcileReport: ...
```

### 4.2 Strategy 1: Kubernetes Native Gang Scheduling (`strategy_id = "k8s-native"`)

In `k8s-native` mode:
- **Cluster Setup**: Uses standard `scheduling.k8s.io/v1` `PriorityClass`es (`kube-sim-critical`, `kube-sim-high`, `kube-sim-normal`, `kube-sim-spot`).
- **Long-running Inference / Interactive Services**: Emitted as real `apps/v1 Deployment` objects (or fast-seeded `ReplicaSet` + pre-bound sculpted `Pod`s with `ownerReferences` for post-churn baseline fleet speed at 2,500–5,000 nodes).
- **Multi-Pod Gang Training / Finetuning Workloads**: Emitted as a coordinated triad in `kube-sim-workloads`:
  1. `batch/v1 Job` (created first to obtain its `metadata.uid` so `Workload` and `PodGroup` can set `ownerReferences` pointing to the `Job` for automatic garbage collection and YAML Inspector discovery, **or** `Workload` + `PodGroup` created first and patched with `ownerReferences` right after `Job` creation so Pods immediately find the `PodGroup` when `kube-scheduler` sees them!):
     > **Ordering Rule**: Always create `Workload` and `PodGroup` **before** creating the `batch/v1 Job` (then `PATCH` `ownerReferences` onto `Workload` and `PodGroup` referencing the `Job`'s `uid`). That guarantees `PodGroup` already exists in `kube-scheduler`'s informer cache the instant `job-controller` creates the Pods!

#### Concrete `k8s-native` Manifests (`K8s v1.36.1` `scheduling.k8s.io/v1alpha2`)
```yaml
apiVersion: scheduling.k8s.io/v1alpha2
kind: Workload
metadata:
  name: wl-train-llama70b-01
  namespace: kube-sim-workloads
  labels:
    kube-sim.io/workload-id: wl-train-llama70b-01
    kube-sim.io/strategy: k8s-native
spec:
  podGroupTemplates:
    - name: workers
      schedulingPolicy:
        gang:
          minCount: 4
---
apiVersion: scheduling.k8s.io/v1alpha2
kind: PodGroup
metadata:
  name: wl-train-llama70b-01-workers
  namespace: kube-sim-workloads
  labels:
    kube-sim.io/workload-id: wl-train-llama70b-01
    kube-sim.io/strategy: k8s-native
spec:
  podGroupTemplateRef:
    workload:
      workloadName: wl-train-llama70b-01
      podGroupTemplateName: workers
  schedulingPolicy:
    gang:
      minCount: 4
---
apiVersion: batch/v1
kind: Job
metadata:
  name: wl-train-llama70b-01
  namespace: kube-sim-workloads
  labels:
    kube-sim.io/workload-id: wl-train-llama70b-01
    kube-sim.io/workload-type: pretraining
    kube-sim.io/priority-class: high
    kube-sim.io/strategy: k8s-native
spec:
  parallelism: 4
  completions: 4
  completionMode: Indexed
  template:
    metadata:
      labels:
        kube-sim.io/workload-id: wl-train-llama70b-01
        kube-sim.io/workload-type: pretraining
        kube-sim.io/priority-class: high
        kube-sim.io/gang-id: wl-train-llama70b-01-workers
        kube-sim.io/gang-size: "4"
      annotations:
        kube-sim.io/util-profile: compute-bound
        kube-sim.io/target-gpu-sku: NVIDIA-H100-80GB
    spec:
      schedulerName: default-scheduler # or binpack-scheduler
      priorityClassName: kube-sim-high
      schedulingGroup:
        podGroupName: wl-train-llama70b-01-workers
      restartPolicy: Never
      nodeSelector:
        nvidia.com/gpu.product: NVIDIA-H100-80GB
        kube-sim.io/spine: spine-00
      tolerations:
        - key: nvidia.com/gpu
          operator: Exists
          effect: NoSchedule
        - key: kwok.x-k8s.io/node
          operator: Exists
          effect: NoSchedule
      containers:
        - name: trainer
          image: registry.k8s.io/pause:3.10
          resources:
            requests:
              cpu: "64"
              memory: "512Gi"
              nvidia.com/gpu: "8"
            limits:
              nvidia.com/gpu: "8"
```
- **Live Behavior**:
  - When `spine-00` only has `2` empty 8-GPU H100 nodes (and `16` free H100 GPUs fragmented in `1–2` GPU holes on other nodes), `kube-scheduler` evaluates all 4 pods atomically via `GangScheduling`, sees only `2 < minCount(4)` fit, **binds 0 pods** (preventing partial-allocation deadlock!), and marks `PodGroupScheduled=False` (`reason: Unschedulable`).
  - The instant a user clicks **Add Node (`h100-whole` x 2)** or **Evicts** two blocking workloads, `kube-scheduler` atomically binds all 4 pods and `kwok-controller` transitions them to `Running`!

---

### 4.3 Strategy 2: Kueue (`strategy_id = "kueue"`, `v0.18.1` + TAS + `JobSet`)

#### Cluster-Scoped Kueue Resources Seeded (`kueue.x-k8s.io/v1beta2`)
1. **`Topology` (`kube-sim-fabric`)**: Mirrors `kube-sim`'s exact 4-tier datacenter hierarchy for Topology-Aware Scheduling (TAS):
   ```yaml
   apiVersion: kueue.x-k8s.io/v1beta2
   kind: Topology
   metadata:
     name: kube-sim-fabric
   spec:
     levels:
       - nodeLabel: topology.kubernetes.io/zone
       - nodeLabel: kube-sim.io/spine
       - nodeLabel: topology.kubernetes.io/rack
       - nodeLabel: kubernetes.io/hostname
   ```
2. **6 `ResourceFlavor`s** (one per hardware pool, bound to `topologyName: kube-sim-fabric`):
   - `rf-h100-whole` (`nodeLabels: {"kube-sim.io/node-pool": "h100-whole"}`, GPU `NoSchedule` taint)
   - `rf-a100-whole` (`nodeLabels: {"kube-sim.io/node-pool": "a100-whole"}`, GPU `NoSchedule` taint)
   - `rf-a100-mig` (`nodeLabels: {"kube-sim.io/node-pool": "a100-mig"}`, GPU `NoSchedule` taint)
   - `rf-l40s-whole` (`nodeLabels: {"kube-sim.io/node-pool": "l40s-whole"}`, GPU `NoSchedule` taint)
   - `rf-l4-shared` (`nodeLabels: {"kube-sim.io/node-pool": "l4-shared"}`, GPU `NoSchedule` taint)
   - `rf-cpu-standard` (`nodeLabels: {"kube-sim.io/node-pool": "cpu-standard"}`)
3. **`ClusterQueue` Cohort (`cohortName: "gpu-fleet"`) & `LocalQueue`s**:
   - `cq-training` (`lq-training`), `cq-inference` (`lq-inference`), `cq-opportunistic` (`lq-opportunistic`), whose aggregate `nominalQuota` across the cohort equals the exact installed node-pool capacities of the active scenario (dynamically updated if nodes are added/removed via `/api/nodes`!).
   - Preemption configured on `cq-training` and `cq-inference`:
     ```yaml
     preemption:
       withinClusterQueue: LowerPriority
       reclaimWithinCohort: Any
       borrowWithinCohort:
         policy: LowerPriority
     ```
4. **How Baseline Sculpted Fragmentation Interacts Cleanly with Kueue**:
   - **Critical Design Detail**: Kueue's `ClusterQueue` tracks quota consumption *only* across Kueue-admitted `Workload`s (it does not subtract unmanaged naked `Pod`s from `ClusterQueue` nominal quota, although TAS *does* inspect node capacities).
   - **Clean Solution**:
     - For `default-500` and `fragmented-hotspot` (`500` nodes), baseline workloads are created with a matching pre-admitted Kueue `Workload` (or submitted via Kueue `Job`s while keeping `kube-sim.io/gpu-indices` annotations for sub-node NVLink slot sculpting), **OR** `ClusterQueue` `nominalQuota` is dynamically computed as `installed_pool_capacity - unmanaged_baseline_usage` (and updated whenever an unmanaged baseline workload or node is added/deleted).
     - Even better: for `500`-node presets, making `idle-hoarder` and `spot-opportunistic` workloads **real Kueue-managed `Job`s** in `lq-opportunistic` means a newly submitted `critical` H100 gang in `lq-training` can **authentically trigger Kueue preemption** of opportunistic hoarders, or wait in `QuotaReserved=False` until capacity frees up!
     - For `stress-2500` and `stress-5000`, baseline Running pods continue using fast bulk creation (`< 8s`) while a calibrated `baseline-reservation` Kueue `Workload` (or adjusted `nominalQuota`) accounts for baseline pool usage so live queued `Job`s/`JobSet`s experience 100% accurate Kueue admission!
5. **Kueue `Job` / `JobSet` Manifests**:
   - Single-role gangs use `batch/v1 Job` (`suspend: true`, `labels["kueue.x-k8s.io/queue-name"]: "lq-training"`).
   - Multi-role distributed training gangs (e.g., `leader` + `workers`) use **`jobset.x-k8s.io/v1alpha2 JobSet`** (`suspend: true`, `labels["kueue.x-k8s.io/queue-name"]: "lq-training"`).
   - Spine/Rack topology-constrained gangs include TAS annotations on the pod template:
     - Single-spine gang: `kueue.x-k8s.io/podset-required-topology: "kube-sim.io/spine"`
     - Single-rack gang: `kueue.x-k8s.io/podset-required-topology: "topology.kubernetes.io/rack"`
     - General bin-packed gang: `kueue.x-k8s.io/podset-preferred-topology: "kubernetes.io/hostname"`

---

### 4.4 Contrasting `raw` vs `k8s-native` vs `kueue` on Identical Presets (Educational Payoff!)

Running the **exact same preset** (e.g., `fragmented-hotspot`) under all three strategies lets users directly observe real-world scheduler tradeoffs:
1. **`raw` (No Gang / Queue)**: Two competing `4 × 8-GPU` H100 `Job`s when only `4` empty H100 nodes exist can each grab `2` nodes (`2/4` Running, `2/4` Unschedulable)—**classic GPU gang deadlock** (`32` H100 GPUs allocated doing `0%` useful training!).
2. **`k8s-native` (`scheduling.k8s.io/v1alpha2 PodGroup`)**: `kube-scheduler` atomically binds `4/4` pods of the higher-priority `Job` (`Running`) and holds the second `Job` at `0/4` (`PodGroupScheduled=False`, zero wasted GPUs!). However, non-TAS jobs without `PodGroup` or multi-team fairness have no cohort quota or TAS rack assignment.
3. **`kueue` (`v0.18.1` + TAS)**: Holds excess `Job`/`JobSet`s **suspended before Pods even hit `kube-scheduler`** (`QuotaReserved=False`), enforces multi-team `ClusterQueue` quotas & cohort preemption, and uses **TAS (`Topology`)** to pack gangs onto a single `rack` or `spine` automatically! And if a non-TAS Kueue job passes aggregate quota check (`16` scattered free GPUs >= `2 × 8` request) while nodes are fragmented, users see `QuotaReserved=True` followed by `kube-scheduler` `FRAGMENTED_GPU` (`PodsReady=False`)—demonstrating *why* TAS (`topologyName`) is essential in fragmented GPU fleets!

---

## 5. Backend Watchers, Diagnostics & YAML Inspector (`backend/`)

### 5.1 State & Watch Extensions (`backend/app/state_manager.py` & `k8s_client.py`)
1. **Strategy State Tracking**:
   - Read active strategy & scoring profile from namespace `kube-sim-workloads` annotations:
     - `kube-sim.io/active-preset`
     - `kube-sim.io/active-strategy` (`"k8s-native" | "kueue" | "raw"`)
     - `kube-sim.io/scoring-profile` (`"spread" | "binpack"`)
2. **Additional Lightweight Watchers / List Sync in `kube-sim-workloads`**:
   - Alongside `/api/v1/nodes` and `/api/v1/namespaces/kube-sim-workloads/pods`, watch (with graceful 404/optional handling if CRD/API is disabled):
     - `batch/v1` `Jobs` (`/apis/batch/v1/namespaces/kube-sim-workloads/jobs`) & `jobset.x-k8s.io/v1alpha2` `JobSets` — **essential for Kueue**, because a suspended Kueue `Job` (`spec.suspend: true`) has **0 `Pod`s** until `QuotaReserved=True`! Watching `Job`s/`JobSet`s + Kueue `Workload`s ensures suspended queued workloads appear in the `Pending / Queued` Workload Panel immediately with their exact resource requests and Kueue queue reason!
     - `scheduling.k8s.io/v1alpha2` `PodGroups` (`/apis/scheduling.k8s.io/v1alpha2/namespaces/kube-sim-workloads/podgroups`) — surfaces `PodGroupScheduled` condition (`reason`, `message`) on `k8s-native` gangs.
     - `kueue.x-k8s.io/v1beta2` `Workloads` (`/apis/kueue.x-k8s.io/v1beta2/namespaces/kube-sim-workloads/workloads`) and `ClusterQueues` (`/apis/kueue.x-k8s.io/v1beta2/clusterqueues`) — surfaces `QuotaReserved`, `Admitted`, `Evicted`, `Preempted`, and `PodsReady` conditions + live ClusterQueue quota utilization!

### 5.2 Diagnostics & Failure Classifier Updates (`backend/app/diagnostics.py` & `schemas.py`)
Extend `FailureCategory` (backward-compatible union) and `WorkloadItem`:
- Add two real scheduling failure/wait categories to `FailureCategory`:
  - `"QUOTA_QUEUED"` — Held by Kueue (`QuotaReserved=False`, e.g., insufficient `ClusterQueue`/cohort quota or TAS topology domain unavailable) before Pod creation.
  - `"PREEMPTED"` — Evicted/preempted by Kueue or `kube-scheduler` (`Evicted=True` / `Preempted`).
  - Update `"GANG_QUORUM_WAIT"` to trigger on **real** `scheduling.k8s.io/v1alpha2` `PodGroup` (`PodGroupScheduled=False` while individual pod fits exist, or gang `minCount` unsatisfied) instead of legacy fake `schedulingGates`.
- Add optional strategy metadata fields on `WorkloadItem` (and `ClusterSnapshot`):
  ```typescript
  export type SchedulingStrategyId = "k8s-native" | "kueue" | "raw";
  export type ScoringProfileId = "spread" | "binpack";

  // Added to ClusterSnapshot & ScenariosResponse:
  activeStrategy: SchedulingStrategyId;
  scoringProfile: ScoringProfileId;
  strategies: SchedulingStrategyInfo[];
  queues?: QueueSummary[]; // Populated when activeStrategy === "kueue"

  // Added to WorkloadItem:
  controllerKind: "Pod" | "Job" | "JobSet" | "Deployment";
  schedulerStrategy: SchedulingStrategyId;
  queueName: string | null;          // e.g. "lq-training" in Kueue mode
  admissionStatus: string | null;    // e.g. "Admitted", "QuotaQueued", "GangWaiting", "PodsReadyWait"
  ```
- **X-Ray Diagnosis Works Even for Suspended Kueue `Job`s (0 Pods!)**:
  - When a Kueue `Job` or `JobSet` is suspended (`0` Pods created yet), `k8s_parser.py` extracts a synthetic `ParsedPod` blueprint directly from `job.spec.template` (`parallelism` = gang size, container GPU/CPU/RAM requests, `nodeSelector`, and TAS `podset-required-topology` annotation)! Clicking a suspended Kueue `Job` in the UI still lights up **5,000-node X-Ray Mode** showing every node/rack/spine fit & rejection reason!

### 5.3 Multi-Doc Real YAML Inspector (`backend/app/state_manager.py` & `manifests.py`)
Build directly on top of Sibling 1's `_fetch_workload_owners` in `backend/app/state_manager.py`:
1. Keep `_fetch_workload_owners` (`Pod` -> `ReplicaSet` -> `Deployment`, or `Pod` -> `Job` -> `JobSet`).
2. Extend `yaml_for_workload(workload_id)` to also resolve:
   - **When workload is a suspended `Job` / `JobSet` (0 Pods)**: include the cached `Job` / `JobSet` manifest directly.
   - **In `k8s-native` mode**: look up `Pod.spec.schedulingGroup.podGroupName` -> fetch `scheduling.k8s.io/v1alpha2` `PodGroup` -> follow `spec.podGroupTemplateRef.workload.workloadName` -> fetch `scheduling.k8s.io/v1alpha2` `Workload`.
   - **In `kueue` mode**: look up matching `kueue.x-k8s.io/v1beta2` `Workload` owning/referencing the `Job` or `JobSet` (`ownerReferences` match on `Job.metadata.uid`), plus its `LocalQueue`.
3. Add highlight jump-paths in `manifests.py`: `"spec.schedulingGroup"`, `"spec.schedulingPolicy"`, `"spec.podGroupTemplates"`, `"spec.podSets"`, `"status.admission"`.

### 5.4 New / Updated REST Endpoints (`backend/app/main.py`)
- `POST /api/scenarios/{preset_id}/apply` — Accept optional JSON body or query params `{ strategy?: SchedulingStrategyId, scoringProfile?: ScoringProfileId }` (defaulting to current active strategy or `"k8s-native"`), passing `--strategy <strategy> --scoring <scoring>` to `scripts/seed.sh`.
- `POST /api/strategy/apply` — Re-seeds the *currently active preset* under a newly selected `strategy` / `scoringProfile` in one click so users can A/B compare `raw` vs `k8s-native` vs `kueue` on the same preset!
- `DELETE /api/workloads/{workload_id}` — Deletes the owning `Job` / `JobSet` / `Deployment` (with `propagationPolicy: Foreground` or cascading pod deletion) in `kube-sim-workloads`, returning updated `ClusterSnapshot` so users can evict blockers and watch live gang admission!
- Also update `POST /api/nodes` and `DELETE /api/nodes/{name}`: when `activeStrategy == "kueue"`, dynamically patch the matching `ResourceFlavor`'s `ClusterQueue` nominal quota (+/- the node's CPU/RAM/GPU capacity) so adding an H100 node immediately expands Kueue quota as well as `kube-scheduler` node inventory!

---

## 6. Frontend Controls & Comparison UX (`ui/`)

1. **Top Control Bar (`ScenarioControls.tsx` / `TopHeaderBar.tsx`)**:
   - Add a **Strategy Selector** right next to `Scenario preset`:
     - Dropdown / Segmented pill: `K8s Native Gang (1.36)` | `Kueue (v0.18 + TAS)` | `Raw Scheduler (No Gang)`
     - Optional compact toggle: `Spread` vs `Bin-Pack`
   - Switching Strategy and clicking **Apply** triggers `POST /api/scenarios/{activePreset}/apply` with the chosen strategy, showing live seeding progress (`"Applying 'fragmented-hotspot' with Kueue (TAS + Cohort)..."`).
2. **Workloads Panel & Focus View (`WorkloadsPanel.tsx` & `WorkloadsFocusView.tsx`)**:
   - Display crisp badges on each workload row:
     - Controller kind pill (`Job`, `JobSet`, `Deploy`)
     - Strategy status badge:
       - `k8s-native`: `PodGroup 0/4 Ready` or `PodGroup Scheduled (4/4)`
       - `kueue`: `lq-training · QuotaQueued`, `TAS: spine-00`, `Admitted`, or `Preempted`
       - `raw`: `Partial Deadlock (2/4 Running!)` highlighted in warning amber/rose when `runningPods > 0 && unschedulablePods > 0`!
   - When `activeStrategy === "kueue"`, show a compact collapsible **Kueue Cohort & Queue Quota Strip** at the top of the Workloads Panel (`cq-training`, `cq-inference`, `cq-opportunistic` GPU quota used / nominal / borrowed).
   - Add an **Evict / Terminate** icon button on workloads (especially highlighted on `idle-hoarder` workloads!) so users can free GPUs in one click and watch queued gangs schedule live on the 1 Hz canvas.

---

## 7. Legacy Code & Workarounds to Clean Out

Per project direction (*"clean out any legacy code/features that no longer make sense after this"*), remove all Phase 1 `--runtime=binary` workarounds cleanly:

| Legacy Item | Location(s) | Clean Replacement |
| :--- | :--- | :--- |
| `--runtime=binary` & host binary downloads | `infra/kwok/kwokctl-config.yaml`, `scripts/cluster.sh`, `docs/ARCHITECTURE.md`, `README.md` | Docker-based KWOK `v0.8.0` (`--runtime=docker`), containerized `v1.36.1` control plane + `kueue` + `jobset` |
| Overwriting `.kwok/clusters/kube-sim/kubeconfig` | `scripts/cluster.sh`, `scripts/seed.sh`, `scripts/seeder/kube_sim_seeder/cli.py`, `backend/app/config.py` | Read host kubeconfig `.kwok/clusters/kube-sim/kubeconfig.yaml` without touching container-mounted `kubeconfig` |
| Static fake `spec.schedulingGates: [{"name": "kube-sim.io/gang-quorum"}]` | `scripts/seeder/kube_sim_seeder/scenarios.py`, `cli.py`, `backend/app/demo_generator.py`, `backend/app/diagnostics.py` | Real `scheduling.k8s.io/v1alpha2 PodGroup` (`k8s-native`) and `kueue.x-k8s.io/v1beta2 Workload` (`kueue`) that dynamically unblock when capacity arrives |
| Standalone ownerless `Pod`s for queued/incoming jobs | `scripts/seeder/kube_sim_seeder/scenarios.py`, `cli.py` | Real `batch/v1 Job`, `jobset.x-k8s.io/v1alpha2 JobSet`, and `apps/v1 Deployment` workloads |
| Outdated fake `kube-sim.io/v1alpha1 Workload` doc mentions | `docs/ARCHITECTURE.md` line 171, tests/comments *(already removed in `backend/app/manifests.py` & `state_manager.py`)* | Multi-doc real K8s YAML (`Job`/`JobSet`/`Deployment` + `PodGroup`/`Workload` + `Pod`s) |

---

## 8. Parallel Implementation Work-Package Breakdown

Once the user confirms the decisions in Section 0, implementation splits cleanly into **3 parallel work packages** (after a quick 5-minute schema sync or with exact wire contract locked):

### WP-1: Docker KWOK `v0.8.0` Control Plane & Pluggable Strategy Seeder
- **Owned Paths**: `infra/**`, `scripts/**`, `Makefile`, `README.md`
- **Deliverables**:
  1. Update `infra/kwok/kwokctl-config.yaml` + add `infra/kwok/kube-scheduler-config.yaml` (`default-scheduler` + `binpack-scheduler`).
  2. Cut `scripts/cluster.sh` over to `--runtime=docker` (`v1.36.1`, `GenericWorkload=true,GangScheduling=true,WorkloadWithJob=true`, `scheduling.k8s.io/v1alpha2=true`, `--enable=kueue,jobset`), fix `.kwok/clusters/kube-sim/kubeconfig.yaml` host path, wait for Kueue webhook readiness, and bootstrap cluster `PriorityClass`es.
  3. Refactor `scripts/seeder/` with `strategies/{raw,k8s_native,kueue}.py`, update `scripts/seed.sh` to accept `--strategy <k8s-native|kueue|raw>` and `--scoring <spread|binpack>`, remove fake `kube-sim.io/gang-quorum` `schedulingGates`, and add integration verification across all 3 strategies.

### WP-2: Backend Strategy Watchers, Queue/Gang Diagnostics, YAML & Eviction API
- **Owned Paths**: `backend/**`
- **Deliverables**:
  1. Update `DEFAULT_KUBECONFIG_PATH` in `backend/app/config.py` to `.kwok/clusters/kube-sim/kubeconfig.yaml` (with legacy fallback).
  2. Extend `state_manager.py` + `k8s_parser.py` to watch `Jobs`, `JobSets`, `scheduling.k8s.io/v1alpha2 PodGroups`, and `kueue.x-k8s.io/v1beta2 Workloads` + `ClusterQueues` (including suspended 0-pod Kueue `Job`s!).
  3. Update `diagnostics.py` (`QUOTA_QUEUED`, `PREEMPTED`, authentic `GANG_QUORUM_WAIT`, and X-Ray node fit for suspended `Job` templates).
  4. Extend `yaml_for_workload` to include `PodGroup` + `scheduling.k8s.io/v1alpha2 Workload` and Kueue `Workload` manifests.
  5. Add strategy parameters to `POST /api/scenarios/{preset_id}/apply`, add `DELETE /api/workloads/{workload_id}`, sync Kueue `ClusterQueue` quota on `POST/DELETE /api/nodes`, update `demo_generator.py`, and add pytest unit/integration tests.

### WP-3: Frontend Strategy Selector, Queue Telemetry & Interactive Unblocking UX
- **Owned Paths**: `ui/**`, `docs/ARCHITECTURE.md`
- **Deliverables**:
  1. Extend `ui/src/types/cluster.ts` and `clusterStore.ts` with `activeStrategy`, `scoringProfile`, `queues`, workload admission badges, and `evictWorkload(workloadId)`.
  2. Update `ScenarioControls.tsx` with the **Strategy Selector** (`K8s Native Gang` / `Kueue` / `Raw`) and optional `Spread` / `Bin-Pack` toggle.
  3. Update `WorkloadsPanel.tsx` and `WorkloadsFocusView.tsx` with Kueue Cohort Quota strip, `Job`/`JobSet`/`Deploy` badges, partial-deadlock callout in `raw` mode, and one-click **Evict Workload** action.
  4. Update Vitest component/store tests and refresh `docs/ARCHITECTURE.md` to reflect Phase 2 architecture.
