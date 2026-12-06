This is a tool to simulate and visualize scheduling in large-scale Kubernetes clusters.

Start:

```sh
make run
```

Stop:

```sh
make stop
```

---

> AI-generated content below.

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
| **Full-Stack Launcher** | `scripts/run.sh`, `scripts/stop.sh` | `make run` / `make stop` | One-command bootstrap & lifecycle for KWOK, seeder, FastAPI backend, and Vite UI |
| **KWOK Control Plane** | `infra/kwok/`, `scripts/cluster.sh` | `./.kwok/clusters/kube-sim/kubeconfig` | Binary-mode `etcd` + `kube-apiserver` + `kube-scheduler` + `kwok-controller` (`v0.8.0`, QPS/burst tuned) |
| **Async Scenario Seeder** | `scripts/seeder/`, `scripts/seed.sh` | Namespace `kube-sim-workloads` | High-concurrency `aiohttp` + `orjson` seeder creating 500–5,000 nodes + `/status` extended resources + workloads |
| **Backend Bridge & Simulator** | `backend/` | `http://127.0.0.1:8765` | FastAPI K8s watcher, deterministic GPU/MIG/shared slot mapper, 1 Hz NumPy utilization ticker, X-Ray failure classifier |
| **High-Scale Web UI** | `ui/` | `http://127.0.0.1:5173` | `<canvas>` Spine/Rack topology overview + `@tanstack/react-virtual` Node Inspector cards + Click-to-Highlight X-Ray |

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the complete wire schema and label/annotation specification.

---

## Quickstart

### Single-Command Launch (`make run`)
Start the entire stack (auto-installs KWOK binaries & local dependencies if missing, brings up the `kube-sim` KWOK cluster, seeds `default-500` on first boot, and launches FastAPI `:8765` + Vite `:5173`):
```bash
make run
```
Open **`http://127.0.0.1:5173`** in your browser. Press **`Ctrl+C`** (or run `make stop` from another terminal) to cleanly stop the UI, backend, and KWOK control-plane processes.

`make run` refreshes the `kwok-kube-sim` entry in `~/.kube/config` on each launch. If you already have a different active context, use `kubectl --context kwok-kube-sim get nodes` to query the simulator.

To launch or force-reseed with a specific scenario preset:
```bash
make run PRESET=fragmented-hotspot RESEED=1
```

### Build and save a small scenario

1. Choose **Empty Cluster** in the **Scenario preset** dropdown and click **Apply**. This resets the simulated nodes and workloads.
2. In **Nodes & Topology**, enter a node name, choose a **Node type**, and click **Add node**. To remove a node and its assigned simulator pods, open the node inspector and click **Remove node**.
3. Click **Save** to download the current scenario as JSON. Use **Load** to restore it from that file. Use the same simulator mode, live or **Offline Preview**, when loading a saved scenario.

Use `make run PRESET=empty RESEED=1` to start with a fresh empty scenario from the command line. Plain `make run` resumes the initialized cluster, including a scenario with zero nodes.

---

### Individual Component Commands

#### 1. Install KWOK Binaries & Manage Cluster Lifecycle
```bash
make install-kwok
make cluster-up
```
This downloads `kwokctl` and `kwok` (`v0.8.0`, `linux/amd64`) into `./bin/`, starts the `kube-sim` cluster using Docker, ensures namespace `kube-sim-workloads` exists, and writes the host kubeconfig to `./.kwok/clusters/kube-sim/kubeconfig.yaml`.

#### 2. Seed a Cluster Scenario
```bash
# Default 500-node heterogeneous AI fleet
make seed PRESET=default-500

# Other built-in presets:
make seed PRESET=empty
make seed PRESET=fragmented-hotspot
make seed PRESET=stress-2500
make seed PRESET=stress-5000
```

Inspect live Kubernetes nodes and scheduler decisions directly with `kubectl`:
```bash
export KUBECONFIG="$(./scripts/cluster.sh kubeconfig)"
kubectl get nodes -L kube-sim.io/node-pool,nvidia.com/gpu.product,kube-sim.io/spine | head -n 20
kubectl -n kube-sim-workloads get pods -o wide | head -n 30
```

#### 3. Run Backend & Web Visualizer Separately
```bash
# Terminal 1 — FastAPI bridge & 1 Hz simulator (:8765)
make backend

# Terminal 2 — Vite React visualizer (:5173)
make ui
```

---

## Scenario Presets

| Preset ID | Nodes | Topology | Description |
| :--- | ---: | :--- | :--- |
| `empty` | `0` | — | Start with no simulated nodes or workloads and add the node types your test needs. |
| `default-500` | `500` | `4 Spines × 20 Racks/Spine` | Balanced heterogeneous fleet (`120` H100, `100` A100, `80` A100-MIG, `80` L40S, `60` L4-shared, `60` CPU) with Running, `SchedulingGated` Pending, and `Unschedulable` workloads across all 5 pathology modes. |
| `fragmented-hotspot` | `500` | `4 Spines × 20 Racks/Spine` | Severe post-churn swiss-cheese GPU fragmentation (`1–2` free GPUs per node), heavy L40S CPU/RAM stranding, high `idle-hoarder` allocation waste, and heavy multi-GPU queue pressure. |
| `stress-2500` | `2,500` | `8 Spines × 64 Racks` | Mid-large scale fleet (~4,000+ Running pods across ~190 logical workloads + Pending/Unschedulable queues). |
| `stress-5000` | `5,000` | `10 Spines × 125 Racks` | Maximum scale stress test (~7,800+ Running pods + 60+ Pending/Unschedulable workloads). |

---

## Lifecycle & Test Commands

```bash
make run              # Start full stack (KWOK + Seeder + Backend + UI); Ctrl+C stops all
make stop             # Stop UI (:5173), Backend (:8765), and pause KWOK cluster processes
make cluster-status   # Check KWOK cluster health, node count, pod count, and active preset
make test             # Run seeder, backend, and UI test suites
make cluster-down     # Delete the KWOK cluster and wipe its state
```
