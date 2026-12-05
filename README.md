# `kube-sim` — High-Scale Kubernetes GPU Cluster Simulator & Pathology Visualizer

`kube-sim` pairs a **real Kubernetes control plane** (`kube-apiserver`, `kube-scheduler`, `kube-controller-manager`) powered by **KWOK (`--runtime=binary`)** with a **1 Hz vectorized utilization simulator** and a **500–5,000 node Web Visualizer** to expose real-world AI/GPU cluster scheduling pathologies:

1. **Classic GPU Fragmentation**: Multi-GPU training pods (`8× H100` / `8× A100`) blocked as `Unschedulable` even when 100+ GPUs sit free scattered `1–4` per node.
2. **Sub-Node NVLink Domain Splits**: Contiguous 4-GPU NVLink all-reduce jobs blocked when dual-island A100 nodes have `4` free GPUs split `2+2` across separate NVLink domains.
3. **CPU & Host-RAM Resource Stranding**: Free GPUs stranded on nodes whose host vCPUs (`62/64c`) or host RAM (`1524/1536Gi`) are exhausted by preprocessing or checkpoint workloads.
4. **MIG Slice Profile Mismatch**: `3g.40gb` and `7g.80gb` LLM inference deployments blocked when 100% of large MIG slices are occupied despite hundreds of free `1g.10gb` slices.
5. **Spine / Rack Affinity & GPU SKU Exhaustion**: Topology-pinned gangs blocked on a saturated spine/rack while other spines have capacity, alongside total SKU exhaustion and `SchedulingGated` gang-quorum queues.
6. **Allocated vs. Utilized Waste (`idle-hoarder`)**: Side-by-side visualization of 100% allocated GPUs running at `<5%` actual compute utilization.

---

## Architecture Overview

| Component | Path | Endpoint / Output | Description |
| :--- | :--- | :--- | :--- |
| **KWOK Control Plane** | `infra/kwok/`, `scripts/cluster.sh` | `.kwok/clusters/kube-sim/kubeconfig` | Binary-mode `etcd` + `kube-apiserver` + `kube-scheduler` + `kwok-controller` (`v0.7.0`, QPS/burst tuned) |
| **Async Scenario Seeder** | `scripts/seeder/`, `scripts/seed.sh` | Namespace `kube-sim-workloads` | High-concurrency `aiohttp` + `orjson` seeder creating 500–5,000 nodes + `/status` extended resources + workloads |
| **Backend Bridge & Simulator** | `backend/` | `http://127.0.0.1:8765` | FastAPI K8s watcher, deterministic GPU/MIG/shared slot mapper, 1 Hz NumPy utilization ticker, X-Ray failure classifier |
| **High-Scale Web UI** | `ui/` | `http://127.0.0.1:5173` | `<canvas>` Spine/Rack topology overview + `@tanstack/react-virtual` Node Inspector cards + Click-to-Highlight X-Ray |

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the complete wire schema and label/annotation specification.

---

## Quickstart

### 1. Install KWOK Binaries & Start the Simulated K8s Cluster
```bash
make install-kwok
make cluster-up
```
This downloads `kwokctl` and `kwok` (`v0.7.0`, `linux/amd64`) into `./bin/`, starts the `kube-sim` cluster using `--runtime=binary` (no Docker daemon required), ensures namespace `kube-sim-workloads` exists, and writes the kubeconfig to:
```text
/home/nathan/projects/kube-sim/.kwok/clusters/kube-sim/kubeconfig
```

### 2. Seed a Cluster Scenario
```bash
# Default 500-node heterogeneous AI fleet
make seed PRESET=default-500

# Other built-in presets:
make seed PRESET=fragmented-hotspot
make seed PRESET=stress-2500
make seed PRESET=stress-5000
```

Inspect live Kubernetes nodes and scheduler decisions directly with `kubectl`:
```bash
export KUBECONFIG=/home/nathan/projects/kube-sim/.kwok/clusters/kube-sim/kubeconfig
kubectl get nodes -L kube-sim.io/node-pool,nvidia.com/gpu.product,kube-sim.io/spine | head -n 20
kubectl -n kube-sim-workloads get pods -o wide | head -n 30
```

### 3. Launch Backend & Web Visualizer
In two terminals:
```bash
# Terminal 1 — FastAPI bridge & 1 Hz simulator (:8765)
make backend

# Terminal 2 — Vite React visualizer (:5173)
make ui
```
Open **`http://127.0.0.1:5173`** in your browser. Click any `Unschedulable` or `Pending` workload in the queue to activate **X-Ray Fit Mode** across all 500–5,000 nodes, or switch presets live from the UI toolbar.

---

## Scenario Presets

| Preset ID | Nodes | Topology | Description |
| :--- | ---: | :--- | :--- |
| `default-500` | `500` | `4 Spines × 20 Racks/Spine` | Balanced heterogeneous fleet (`120` H100, `100` A100, `80` A100-MIG, `80` L40S, `60` L4-shared, `60` CPU) with Running, `SchedulingGated` Pending, and `Unschedulable` workloads across all 5 pathology modes. |
| `fragmented-hotspot` | `500` | `4 Spines × 20 Racks/Spine` | Severe post-churn swiss-cheese GPU fragmentation (`1–2` free GPUs per node), heavy L40S CPU/RAM stranding, high `idle-hoarder` allocation waste, and heavy multi-GPU queue pressure. |
| `stress-2500` | `2,500` | `8 Spines × 64 Racks` | Mid-large scale fleet (~4,000+ Running pods across ~190 logical workloads + Pending/Unschedulable queues). |
| `stress-5000` | `5,000` | `10 Spines × 125 Racks` | Maximum scale stress test (~7,800+ Running pods + 60+ Pending/Unschedulable workloads). |

---

## Lifecycle & Test Commands

```bash
make cluster-status   # Check KWOK cluster health, node count, pod count, and active preset
make test             # Run seeder blueprint & backend test suites
make cluster-down     # Tear down the KWOK cluster cleanly
```
