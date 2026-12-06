from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from typing import Any

WORKLOAD_NAMESPACE = "kube-sim-workloads"
VALID_PRESETS = ("empty", "default-500", "fragmented-hotspot", "stress-2500", "stress-5000")

GPU_TOLERATIONS = [
    {"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"},
    {"key": "kwok.x-k8s.io/node", "operator": "Exists", "effect": "NoSchedule"},
]

CPU_TOLERATIONS = [
    {"key": "kwok.x-k8s.io/node", "operator": "Exists", "effect": "NoSchedule"},
]


@dataclass
class NodeSpecPlan:
    name: str
    spine: str
    rack: str
    pool: str
    labels: dict[str, str]
    annotations: dict[str, str]
    taints: list[dict[str, str]]
    capacity: dict[str, str]


@dataclass
class ScenarioPlan:
    preset_id: str
    nodes: list[NodeSpecPlan]
    baseline_running_pods: list[dict[str, Any]]
    scheduled_running_pods: list[dict[str, Any]]
    post_schedule_false_island_nodes: list[str]
    pending_gang_pods: list[dict[str, Any]]
    unschedulable_pods: list[dict[str, Any]]
    summary: dict[str, Any] = field(default_factory=dict)


MIG_LAYOUT_A = [
    {"gpu": 0, "slices": ["3g.40gb", "3g.40gb"]},
    {"gpu": 1, "slices": ["3g.40gb", "3g.40gb"]},
    {"gpu": 2, "slices": ["3g.40gb", "3g.40gb"]},
    {"gpu": 3, "slices": ["3g.40gb", "3g.40gb"]},
    {"gpu": 4, "slices": ["2g.20gb", "2g.20gb", "2g.20gb"]},
    {"gpu": 5, "slices": ["2g.20gb", "2g.20gb", "2g.20gb"]},
    {"gpu": 6, "slices": ["1g.10gb"] * 7},
    {"gpu": 7, "slices": ["1g.10gb"] * 7},
]

MIG_LAYOUT_B = [
    {"gpu": 0, "slices": ["7g.80gb"]},
    {"gpu": 1, "slices": ["7g.80gb"]},
    {"gpu": 2, "slices": ["3g.40gb", "3g.40gb"]},
    {"gpu": 3, "slices": ["3g.40gb", "3g.40gb"]},
    {"gpu": 4, "slices": ["3g.40gb", "3g.40gb"]},
    {"gpu": 5, "slices": ["1g.10gb"] * 7},
    {"gpu": 6, "slices": ["1g.10gb"] * 7},
    {"gpu": 7, "slices": ["1g.10gb"] * 7},
]

MIG_LAYOUT_C = [{"gpu": i, "slices": ["1g.10gb"] * 7} for i in range(8)]


def _mig_capacity_from_layout(layout: list[dict[str, Any]]) -> dict[str, str]:
    counts: dict[str, int] = {}
    for entry in layout:
        for sl in entry["slices"]:
            key = f"nvidia.com/mig-{sl}"
            counts[key] = counts.get(key, 0) + 1
    return {k: str(v) for k, v in sorted(counts.items())}


def _make_node(
    *,
    name: str,
    spine: str,
    rack: str,
    pool: str,
    mig_variant: str | None = None,
    free_nvlink4: bool = False,
    free_nvlink2: bool = False,
) -> NodeSpecPlan:
    labels: dict[str, str] = {
        "kubernetes.io/os": "linux",
        "kubernetes.io/arch": "amd64",
        "kubernetes.io/hostname": name,
        "topology.kubernetes.io/zone": "us-sim-1a",
        "kube-sim.io/spine": spine,
        "topology.kubernetes.io/rack": rack,
        "kube-sim.io/node-pool": pool,
        "kube-sim.io/managed": "true",
        "kube-sim.io/free-nvlink4-island": "true" if free_nvlink4 else "false",
        "kube-sim.io/free-nvlink2-island": "true" if free_nvlink2 else "false",
    }
    annotations: dict[str, str] = {
        "kwok.x-k8s.io/node": "fake",
    }
    taints: list[dict[str, str]] = []

    if pool == "h100-whole":
        labels.update(
            {
                "kube-sim.io/network-tier": "infiniband-ndr",
                "nvidia.com/gpu.present": "true",
                "nvidia.com/gpu.product": "NVIDIA-H100-80GB",
                "nvidia.com/gpu.memory": "81920",
                "nvidia.com/gpu.count": "8",
                "kube-sim.io/gpu-mode": "whole",
                "nvidia.com/mig.strategy": "none",
                "kube-sim.io/nvlink-domain-size": "8",
                "kube-sim.io/hourly-cost-usd": "32.80",
            }
        )
        capacity = {"cpu": "192", "memory": "1536Gi", "pods": "110", "nvidia.com/gpu": "8"}
        taints = [{"key": "nvidia.com/gpu", "value": "present", "effect": "NoSchedule"}]
    elif pool == "a100-whole":
        labels.update(
            {
                "kube-sim.io/network-tier": "infiniband-ndr",
                "nvidia.com/gpu.present": "true",
                "nvidia.com/gpu.product": "NVIDIA-A100-80GB",
                "nvidia.com/gpu.memory": "81920",
                "nvidia.com/gpu.count": "8",
                "kube-sim.io/gpu-mode": "whole",
                "nvidia.com/mig.strategy": "none",
                "kube-sim.io/nvlink-domain-size": "4",
                "kube-sim.io/hourly-cost-usd": "19.20",
            }
        )
        capacity = {"cpu": "128", "memory": "1024Gi", "pods": "110", "nvidia.com/gpu": "8"}
        taints = [{"key": "nvidia.com/gpu", "value": "present", "effect": "NoSchedule"}]
    elif pool == "a100-mig":
        layout = (
            MIG_LAYOUT_A
            if mig_variant == "A"
            else MIG_LAYOUT_B
            if mig_variant == "B"
            else MIG_LAYOUT_C
        )
        strategy = "single" if mig_variant == "C" else "mixed"
        annotations["kube-sim.io/mig-layout"] = json.dumps(layout, separators=(",", ":"))
        labels.update(
            {
                "kube-sim.io/network-tier": "roce-400g",
                "nvidia.com/gpu.present": "true",
                "nvidia.com/gpu.product": "NVIDIA-A100-80GB",
                "nvidia.com/gpu.memory": "81920",
                "nvidia.com/gpu.count": "8",
                "kube-sim.io/gpu-mode": "mig",
                "nvidia.com/mig.strategy": strategy,
                "kube-sim.io/nvlink-domain-size": "1",
                "kube-sim.io/hourly-cost-usd": "19.20",
            }
        )
        capacity = {"cpu": "128", "memory": "1024Gi", "pods": "110"}
        capacity.update(_mig_capacity_from_layout(layout))
        taints = [{"key": "nvidia.com/gpu", "value": "present", "effect": "NoSchedule"}]
    elif pool == "l40s-whole":
        labels.update(
            {
                "kube-sim.io/network-tier": "roce-400g",
                "nvidia.com/gpu.present": "true",
                "nvidia.com/gpu.product": "NVIDIA-L40S-48GB",
                "nvidia.com/gpu.memory": "49152",
                "nvidia.com/gpu.count": "4",
                "kube-sim.io/gpu-mode": "whole",
                "nvidia.com/mig.strategy": "none",
                "kube-sim.io/nvlink-domain-size": "2",
                "kube-sim.io/hourly-cost-usd": "7.60",
            }
        )
        capacity = {"cpu": "64", "memory": "256Gi", "pods": "110", "nvidia.com/gpu": "4"}
        taints = [{"key": "nvidia.com/gpu", "value": "present", "effect": "NoSchedule"}]
    elif pool == "l4-shared":
        annotations["kube-sim.io/time-slice-replicas"] = "4"
        labels.update(
            {
                "kube-sim.io/network-tier": "eth-100g",
                "nvidia.com/gpu.present": "true",
                "nvidia.com/gpu.product": "NVIDIA-L4-24GB",
                "nvidia.com/gpu.memory": "24576",
                "nvidia.com/gpu.count": "2",
                "kube-sim.io/gpu-mode": "time-sliced",
                "nvidia.com/mig.strategy": "none",
                "kube-sim.io/nvlink-domain-size": "1",
                "kube-sim.io/hourly-cost-usd": "2.40",
            }
        )
        capacity = {"cpu": "32", "memory": "128Gi", "pods": "110", "nvidia.com/gpu.shared": "8"}
        taints = [{"key": "nvidia.com/gpu", "value": "present", "effect": "NoSchedule"}]
    elif pool == "cpu-standard":
        labels.update(
            {
                "kube-sim.io/network-tier": "eth-100g",
                "nvidia.com/gpu.present": "false",
                "nvidia.com/gpu.product": "NONE",
                "nvidia.com/gpu.memory": "0",
                "nvidia.com/gpu.count": "0",
                "kube-sim.io/gpu-mode": "none",
                "nvidia.com/mig.strategy": "none",
                "kube-sim.io/nvlink-domain-size": "0",
                "kube-sim.io/hourly-cost-usd": "1.80",
            }
        )
        capacity = {"cpu": "128", "memory": "512Gi", "pods": "110"}
    else:
        raise ValueError(f"Unknown node pool: {pool}")

    return NodeSpecPlan(
        name=name,
        spine=spine,
        rack=rack,
        pool=pool,
        labels=labels,
        annotations=annotations,
        taints=taints,
        capacity=capacity,
    )


def _make_pod(
    *,
    name: str,
    workload_id: str,
    workload_type: str,
    priority_class: str,
    util_profile: str,
    cpu: int,
    memory_gi: int,
    gpu_resource: str | None = None,
    gpu_count: int = 0,
    node_name: str | None = None,
    node_selector: dict[str, str] | None = None,
    target_gpu_sku: str | None = None,
    gpu_indices: str | None = None,
    nvlink_contiguous: bool = False,
    gang_id: str | None = None,
    gang_size: int | None = None,
    tolerate_gpu: bool | None = None,
    rack_affinity_workload: str | None = None,
) -> dict[str, Any]:
    labels: dict[str, str] = {
        "kube-sim.io/workload-id": workload_id,
        "kube-sim.io/workload-type": workload_type,
        "kube-sim.io/priority-class": priority_class,
    }
    if gang_id and gang_size:
        labels["kube-sim.io/gang-id"] = gang_id
        labels["kube-sim.io/gang-size"] = str(gang_size)

    annotations: dict[str, str] = {
        "kube-sim.io/util-profile": util_profile,
    }
    if gpu_indices is not None:
        annotations["kube-sim.io/gpu-indices"] = gpu_indices
    if nvlink_contiguous:
        annotations["kube-sim.io/nvlink-contiguous"] = "true"
    if target_gpu_sku:
        annotations["kube-sim.io/target-gpu-sku"] = target_gpu_sku

    reqs: dict[str, str] = {
        "cpu": str(cpu),
        "memory": f"{memory_gi}Gi",
    }
    if gpu_resource and gpu_count > 0:
        reqs[gpu_resource] = str(gpu_count)

    use_gpu_tol = tolerate_gpu if tolerate_gpu is not None else bool(gpu_resource and gpu_count > 0)

    spec: dict[str, Any] = {
        "restartPolicy": "Always",
        "terminationGracePeriodSeconds": 0,
        "tolerations": GPU_TOLERATIONS if use_gpu_tol else CPU_TOLERATIONS,
        "containers": [
            {
                "name": "workload",
                "image": "registry.k8s.io/pause:3.10",
                "resources": {
                    "requests": reqs,
                    "limits": dict(reqs),
                },
            }
        ],
    }
    if node_name:
        spec["nodeName"] = node_name
    if node_selector:
        spec["nodeSelector"] = dict(node_selector)
    if rack_affinity_workload:
        spec["affinity"] = {
            "podAffinity": {
                "requiredDuringSchedulingIgnoredDuringExecution": [
                    {
                        "labelSelector": {
                            "matchLabels": {
                                "kube-sim.io/workload-id": rack_affinity_workload,
                            }
                        },
                        "topologyKey": "topology.kubernetes.io/rack",
                    }
                ]
            }
        }

    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "namespace": WORKLOAD_NAMESPACE,
            "labels": labels,
            "annotations": annotations,
        },
        "spec": spec,
    }


class WorkloadGroupAssigner:
    """Groups baseline running pods into realistic multi-pod logical workloads."""

    def __init__(self, target_group_size: int) -> None:
        self._target_size = max(4, target_group_size)
        self._counters: dict[str, int] = {}
        self._pod_seq: dict[str, int] = {}

    def next_ids(
        self,
        prefix: str,
        workload_type: str,
        priority_class: str,
        util_profile: str,
        is_gang: bool = False,
    ) -> tuple[str, str, str | None, int | None]:
        bucket_key = f"{prefix}:{workload_type}:{priority_class}:{util_profile}:{int(is_gang)}"
        idx = self._counters.get(bucket_key, 0)
        wl_idx = idx // self._target_size + 1
        self._counters[bucket_key] = idx + 1

        wl_id = f"wl-{prefix}-{wl_idx:03d}"
        pod_num = self._pod_seq.get(wl_id, 0)
        self._pod_seq[wl_id] = pod_num + 1
        pod_name = f"{wl_id}-{pod_num:03d}"
        if is_gang:
            return wl_id, pod_name, f"gang-{prefix}-{wl_idx:03d}", self._target_size
        return wl_id, pod_name, None, None


def _build_topology_slots(
    preset_id: str, pool_counts: dict[str, int]
) -> list[tuple[str, str, str]]:
    """Assigns each node deterministically to (spine, rack, pool) keeping racks homogeneous."""
    if preset_id in ("default-500", "fragmented-hotspot"):
        num_spines = 4
        total_racks = 80  # 4 Spines x 20 Racks/spine (6-7 nodes/rack)
    elif preset_id == "stress-2500":
        num_spines = 8
        total_racks = 64  # 8 Spines x 8 Racks/spine (~39 nodes/rack)
    elif preset_id == "stress-5000":
        num_spines = 10
        total_racks = 125  # 10 Spines x 12-13 Racks/spine (40 nodes/rack)
    else:
        raise ValueError(f"Unsupported preset: {preset_id}")

    total_nodes = sum(pool_counts.values())
    racks: list[tuple[str, str, int]] = []
    for r_idx in range(total_racks):
        s_idx = (r_idx * num_spines) // total_racks
        spine = f"spine-{s_idx:02d}"
        # Compute per-spine rack index
        first_r_for_spine = (s_idx * total_racks + num_spines - 1) // num_spines
        local_r = r_idx - first_r_for_spine
        rack = f"rack-s{s_idx:02d}-r{local_r:02d}"
        # Evenly distribute total_nodes across total_racks
        cap = (total_nodes * (r_idx + 1)) // total_racks - (total_nodes * r_idx) // total_racks
        racks.append((spine, rack, cap))

    # Interleave pools across spines so every spine has H100, A100, MIG, L40S, L4, and CPU racks
    spines_map: dict[str, list[tuple[str, int]]] = {}
    for spine, rack, cap in racks:
        spines_map.setdefault(spine, []).append((rack, cap))

    pool_order = [
        "h100-whole",
        "a100-whole",
        "a100-mig",
        "l40s-whole",
        "l4-shared",
        "cpu-standard",
    ]
    remaining = dict(pool_counts)
    slots: list[tuple[str, str, str]] = []

    spine_names = sorted(spines_map.keys())
    for s_idx, spine in enumerate(spine_names):
        spines_left = len(spine_names) - s_idx
        spine_racks = spines_map[spine]
        spine_total_cap = sum(c for _, c in spine_racks)

        # Target pool counts for this spine
        spine_targets: dict[str, int] = {}
        assigned = 0
        for p in pool_order[:-1]:
            share = round(remaining[p] / spines_left)
            share = min(remaining[p], max(0, share))
            spine_targets[p] = share
            assigned += share
        spine_targets[pool_order[-1]] = spine_total_cap - assigned
        # Adjust if rounding exceeded last pool
        if spine_targets[pool_order[-1]] > remaining[pool_order[-1]]:
            diff = spine_targets[pool_order[-1]] - remaining[pool_order[-1]]
            spine_targets[pool_order[-1]] = remaining[pool_order[-1]]
            for p in pool_order[:-1]:
                add = min(diff, remaining[p] - spine_targets[p])
                spine_targets[p] += add
                diff -= add
        elif spine_targets[pool_order[-1]] < 0:
            deficit = -spine_targets[pool_order[-1]]
            spine_targets[pool_order[-1]] = 0
            for p in reversed(pool_order[:-1]):
                take = min(deficit, spine_targets[p])
                spine_targets[p] -= take
                deficit -= take

        flat_pools: list[str] = []
        for p in pool_order:
            flat_pools.extend([p] * spine_targets[p])
            remaining[p] -= spine_targets[p]

        cursor = 0
        for rack, cap in spine_racks:
            for _ in range(cap):
                slots.append((spine, rack, flat_pools[cursor]))
                cursor += 1

    assert len(slots) == total_nodes
    return slots


def generate_scenario(preset_id: str) -> ScenarioPlan:
    if preset_id not in VALID_PRESETS:
        raise ValueError(f"Unknown preset '{preset_id}'. Valid: {', '.join(VALID_PRESETS)}")
    if preset_id == "empty":
        return ScenarioPlan(
            preset_id=preset_id,
            nodes=[],
            baseline_running_pods=[],
            scheduled_running_pods=[],
            post_schedule_false_island_nodes=[],
            pending_gang_pods=[],
            unschedulable_pods=[],
        )

    rng = random.Random(42 if preset_id != "fragmented-hotspot" else 1337)

    scale = (
        1
        if preset_id in ("default-500", "fragmented-hotspot")
        else 5
        if preset_id == "stress-2500"
        else 10
    )
    is_hotspot = preset_id == "fragmented-hotspot"

    pool_counts = {
        "h100-whole": 120 * scale,
        "a100-whole": 100 * scale,
        "a100-mig": 80 * scale,
        "l40s-whole": 80 * scale,
        "l4-shared": 60 * scale,
        "cpu-standard": 60 * scale,
    }

    # Group size keeps logical Running workloads ~120 (500), ~250 (2500), ~350 (5000)
    group_size = 9 if scale == 1 else 17 if scale == 5 else 22
    assigner = WorkloadGroupAssigner(target_group_size=group_size)

    slots = _build_topology_slots(preset_id, pool_counts)

    # Bucket node indices by pool while preserving deterministic (spine, rack, name) order
    pool_slots: dict[str, list[tuple[str, str]]] = {p: [] for p in pool_counts}
    for spine, rack, pool in slots:
        pool_slots[pool].append((spine, rack))

    nodes: list[NodeSpecPlan] = []
    baseline_pods: list[dict[str, Any]] = []
    scheduled_pods: list[dict[str, Any]] = []
    post_schedule_false_island_nodes: list[str] = []

    def pick_util(kind: str) -> str:
        r = rng.random()
        if is_hotspot:
            if kind == "train":
                return (
                    "idle-hoarder"
                    if r < 0.36
                    else "cpu-bottlenecked"
                    if r < 0.58
                    else "vram-heavy"
                    if r < 0.72
                    else "compute-bound"
                )
            return "idle-hoarder" if r < 0.34 else "bursty-inference" if r < 0.80 else "vram-heavy"
        else:
            if kind == "train":
                return (
                    "compute-bound"
                    if r < 0.62
                    else "idle-hoarder"
                    if r < 0.78
                    else "cpu-bottlenecked"
                    if r < 0.90
                    else "vram-heavy"
                )
            return "bursty-inference" if r < 0.68 else "idle-hoarder" if r < 0.84 else "vram-heavy"

    # ------------------------------------------------------------------
    # 1. H100-WHOLE FLEET (8 GPUs, 192c, 1536Gi)
    # Invariants after Step 8:
    # - spine-00 nodes have at most 2 free GPUs except for the hotspot comparison slots.
    # - spine-01+ has `12 * scale` nodes with 3 free GPUs (72c, 512Gi free) -> fits 3-GPU pods globally!
    # - spine-01+ has `8 * scale` nodes with 4 free GPUs + ONLY 12Gi free RAM (64c free CPU) -> STRANDED_BY_RAM!
    # - `4` nodes (scale=1) / `8` (scale>=5) have 4 free GPUs + ample CPU/RAM filled by live kube-scheduler in Step 8!
    # - Remaining fragmented nodes have 1 or 2 free GPUs; full nodes have 0 free GPUs.
    # - The hotspot leaves two empty H100 nodes for the partial vs. atomic placement comparison.
    # ------------------------------------------------------------------
    h100_slots = pool_slots["h100-whole"]
    comparison_rack = h100_slots[0][1]
    sched_h100_count = 4 if scale == 1 else 8
    ram_stranded_h100_target = (10 if is_hotspot else 8) * scale
    three_free_non_s00_target = (8 if is_hotspot else 12) * scale
    frag_h100_target = (68 if is_hotspot else 28) * scale

    sched_h100_assigned = 0
    ram_stranded_h100_assigned = 0
    three_free_assigned = 0
    frag_h100_assigned = 0
    comparison_nodes = 0

    for idx, (spine, rack) in enumerate(h100_slots):
        name = f"node-{spine}-{rack.split('-')[-1]}-h100-{idx + 1:04d}"

        role = "full"
        if is_hotspot and rack == comparison_rack and comparison_nodes < 2:
            role = "comparison_slot"
            comparison_nodes += 1
        elif spine != "spine-00" and sched_h100_assigned < sched_h100_count:
            role = "open4_for_scheduler"
            sched_h100_assigned += 1
        elif spine != "spine-00" and ram_stranded_h100_assigned < ram_stranded_h100_target:
            role = "ram_stranded_4free"
            ram_stranded_h100_assigned += 1
        elif spine != "spine-00" and three_free_assigned < three_free_non_s00_target:
            role = "three_free_other_spine"
            three_free_assigned += 1
        elif frag_h100_assigned < frag_h100_target:
            role = "frag_1_or_2_free"
            frag_h100_assigned += 1

        free_nvlink4 = role in ("open4_for_scheduler", "ram_stranded_4free")
        node = _make_node(
            name=name, spine=spine, rack=rack, pool="h100-whole", free_nvlink4=free_nvlink4
        )
        nodes.append(node)

        if role == "comparison_slot":
            continue
        if role == "open4_for_scheduler":
            post_schedule_false_island_nodes.append(name)
            wl_id, pod_name, gang_id, gang_sz = assigner.next_ids(
                "h100-ft", "finetuning", "high", pick_util("train"), is_gang=True
            )
            baseline_pods.append(
                _make_pod(
                    name=pod_name,
                    workload_id=wl_id,
                    workload_type="finetuning",
                    priority_class="high",
                    util_profile=pick_util("train"),
                    cpu=80,
                    memory_gi=640,
                    gpu_resource="nvidia.com/gpu",
                    gpu_count=4,
                    node_name=name,
                    target_gpu_sku="NVIDIA-H100-80GB",
                    gpu_indices="0,1,2,3",
                    gang_id=gang_id,
                    gang_size=gang_sz,
                )
            )
        elif role == "ram_stranded_4free":
            # 4 GPUs used, 128c used (64c free), 1524Gi RAM used (12Gi free < 16Gi -> RAM-stranded!)
            wl_id, pod_name, _, _ = assigner.next_ids(
                "h100-ckpt", "pretraining", "critical", "vram-heavy"
            )
            baseline_pods.append(
                _make_pod(
                    name=pod_name,
                    workload_id=wl_id,
                    workload_type="pretraining",
                    priority_class="critical",
                    util_profile="vram-heavy",
                    cpu=128,
                    memory_gi=1524,
                    gpu_resource="nvidia.com/gpu",
                    gpu_count=4,
                    node_name=name,
                    target_gpu_sku="NVIDIA-H100-80GB",
                    gpu_indices="0,1,2,3",
                )
            )
        elif role == "three_free_other_spine":
            # 5 GPUs used (4 + 1), leaving 3 free H100 GPUs, 80c free CPU, 640Gi free RAM
            for g_cnt, g_idx, wtype in [
                (4, "0,1,2,3", "finetuning"),
                (1, "4", "inference-realtime"),
            ]:
                uprof = pick_util("train" if g_cnt == 4 else "infer")
                wl_id, pod_name, _, _ = assigner.next_ids(f"h100-m{g_cnt}", wtype, "normal", uprof)
                baseline_pods.append(
                    _make_pod(
                        name=pod_name,
                        workload_id=wl_id,
                        workload_type=wtype,
                        priority_class="normal",
                        util_profile=uprof,
                        cpu=80 if g_cnt == 4 else 32,
                        memory_gi=640 if g_cnt == 4 else 256,
                        gpu_resource="nvidia.com/gpu",
                        gpu_count=g_cnt,
                        node_name=name,
                        target_gpu_sku="NVIDIA-H100-80GB",
                        gpu_indices=g_idx,
                    )
                )
        elif role == "frag_1_or_2_free":
            free_gpus = 2 if (frag_h100_assigned % 2 == 0) else 1
            used_second = 6 - 4 if free_gpus == 2 else 7 - 4
            sec_indices = "4,5" if used_second == 2 else "4,5,6"
            priority = "critical" if is_hotspot and rack == comparison_rack else "normal"
            for g_cnt, g_idx, wtype in [
                (4, "0,1,2,3", "finetuning"),
                (used_second, sec_indices, "inference-realtime"),
            ]:
                uprof = pick_util("train" if g_cnt == 4 else "infer")
                wl_id, pod_name, _, _ = assigner.next_ids(f"h100-fr{g_cnt}", wtype, priority, uprof)
                baseline_pods.append(
                    _make_pod(
                        name=pod_name,
                        workload_id=wl_id,
                        workload_type=wtype,
                        priority_class=priority,
                        util_profile=uprof,
                        cpu=72 if g_cnt == 4 else 40,
                        memory_gi=512 if g_cnt == 4 else 320,
                        gpu_resource="nvidia.com/gpu",
                        gpu_count=g_cnt,
                        node_name=name,
                        target_gpu_sku="NVIDIA-H100-80GB",
                        gpu_indices=g_idx,
                    )
                )
        else:
            # Full 8/8 H100 node: pack as 2x4-GPU on 500-node presets, mostly 1x8-GPU on 5000-node stress
            two_pods = True if scale == 1 else (idx % 3 == 0) if scale == 5 else (idx % 6 == 0)
            if two_pods:
                for half, g_idx in enumerate(("0,1,2,3", "4,5,6,7")):
                    uprof = pick_util("train")
                    wl_id, pod_name, gang_id, gang_sz = assigner.next_ids(
                        "h100-tr4", "finetuning", "high", uprof, is_gang=True
                    )
                    baseline_pods.append(
                        _make_pod(
                            name=pod_name,
                            workload_id=wl_id,
                            workload_type="finetuning",
                            priority_class="high",
                            util_profile=uprof,
                            cpu=88,
                            memory_gi=704,
                            gpu_resource="nvidia.com/gpu",
                            gpu_count=4,
                            node_name=name,
                            target_gpu_sku="NVIDIA-H100-80GB",
                            gpu_indices=g_idx,
                            gang_id=gang_id,
                            gang_size=gang_sz,
                        )
                    )
            else:
                uprof = pick_util("train")
                wl_id, pod_name, gang_id, gang_sz = assigner.next_ids(
                    "h100-pre8", "pretraining", "critical", uprof, is_gang=True
                )
                baseline_pods.append(
                    _make_pod(
                        name=pod_name,
                        workload_id=wl_id,
                        workload_type="pretraining",
                        priority_class="critical",
                        util_profile=uprof,
                        cpu=176,
                        memory_gi=1408,
                        gpu_resource="nvidia.com/gpu",
                        gpu_count=8,
                        node_name=name,
                        target_gpu_sku="NVIDIA-H100-80GB",
                        gpu_indices="0,1,2,3,4,5,6,7",
                        gang_id=gang_id,
                        gang_size=gang_sz,
                    )
                )

    # Live kube-scheduler H100 workload (fills open4_for_scheduler nodes cleanly!)
    for p_i in range(sched_h100_count):
        scheduled_pods.append(
            _make_pod(
                name=f"wl-sched-h100-multinode-01-{p_i:02d}",
                workload_id="wl-sched-h100-multinode-01",
                workload_type="pretraining",
                priority_class="high",
                util_profile="compute-bound",
                cpu=64,
                memory_gi=512,
                gpu_resource="nvidia.com/gpu",
                gpu_count=4,
                node_selector={
                    "nvidia.com/gpu.product": "NVIDIA-H100-80GB",
                    "kube-sim.io/free-nvlink4-island": "true",
                    # Ensure it lands on open4_for_scheduler (which has >=512Gi free RAM, unlike RAM-stranded 12Gi!)
                },
                target_gpu_sku="NVIDIA-H100-80GB",
                nvlink_contiguous=True,
                gang_id="gang-sched-h100-01",
                gang_size=sched_h100_count,
            )
        )

    # ------------------------------------------------------------------
    # 2. A100-WHOLE FLEET (8 GPUs, dual 4-GPU NVLink islands [0..3] & [4..7], 128c, 1024Gi)
    # Invariants after Step 8:
    # - `12 * scale` (or `24` hotspot) nodes have `0,1` and `4,5` occupied -> 4 free GPUs split 2+2 across NVLink islands!
    # - `sched_a100_count` nodes have 4 contiguous free GPUs filled by live kube-scheduler in Step 8!
    # - Remaining fragmented nodes have 1, 2, or 3 free GPUs (`free-nvlink4-island: "false"`).
    # - Full nodes have 0 free GPUs.
    # ------------------------------------------------------------------
    a100_slots = pool_slots["a100-whole"]
    sched_a100_count = 4 if scale == 1 else 8
    split_island_target = (24 if is_hotspot else 12) * scale
    frag_a100_target = (48 if is_hotspot else 28) * scale

    sched_a100_assigned = 0
    split_island_assigned = 0
    frag_a100_assigned = 0

    for idx, (spine, rack) in enumerate(a100_slots):
        name = f"node-{spine}-{rack.split('-')[-1]}-a100-{idx + 1:04d}"

        role = "full"
        if sched_a100_assigned < sched_a100_count:
            role = "open4_island_for_scheduler"
            sched_a100_assigned += 1
        elif split_island_assigned < split_island_target:
            role = "nvlink_split_2plus2"
            split_island_assigned += 1
        elif frag_a100_assigned < frag_a100_target:
            role = "frag_1_to_3_free"
            frag_a100_assigned += 1

        free_nvlink4 = role == "open4_island_for_scheduler"
        node = _make_node(
            name=name, spine=spine, rack=rack, pool="a100-whole", free_nvlink4=free_nvlink4
        )
        nodes.append(node)

        if role == "open4_island_for_scheduler":
            post_schedule_false_island_nodes.append(name)
            uprof = pick_util("train")
            wl_id, pod_name, _, _ = assigner.next_ids("a100-isl", "finetuning", "high", uprof)
            baseline_pods.append(
                _make_pod(
                    name=pod_name,
                    workload_id=wl_id,
                    workload_type="finetuning",
                    priority_class="high",
                    util_profile=uprof,
                    cpu=56,
                    memory_gi=448,
                    gpu_resource="nvidia.com/gpu",
                    gpu_count=4,
                    node_name=name,
                    target_gpu_sku="NVIDIA-A100-80GB",
                    gpu_indices="0,1,2,3",
                    nvlink_contiguous=True,
                )
            )
        elif role == "nvlink_split_2plus2":
            # Occupy 0,1 (domain 0) and 4,5 (domain 1) -> leaves 2,3 and 6,7 free (4 free GPUs, max 2 contiguous!)
            for g_idx, wtype in [("0,1", "inference-realtime"), ("4,5", "notebook-interactive")]:
                uprof = "idle-hoarder" if wtype == "notebook-interactive" else pick_util("infer")
                wl_id, pod_name, _, _ = assigner.next_ids("a100-sp2", wtype, "normal", uprof)
                baseline_pods.append(
                    _make_pod(
                        name=pod_name,
                        workload_id=wl_id,
                        workload_type=wtype,
                        priority_class="normal",
                        util_profile=uprof,
                        cpu=24,
                        memory_gi=192,
                        gpu_resource="nvidia.com/gpu",
                        gpu_count=2,
                        node_name=name,
                        target_gpu_sku="NVIDIA-A100-80GB",
                        gpu_indices=g_idx,
                    )
                )
        elif role == "frag_1_to_3_free":
            free_g = (frag_a100_assigned % 3) + 1  # 1, 2, or 3 free GPUs
            used_second = 4 - free_g  # 3, 2, or 1
            sec_idx = ",".join(str(4 + j) for j in range(used_second))
            uprof1 = pick_util("train")
            wl_id1, pod_name1, _, _ = assigner.next_ids("a100-fr4", "finetuning", "normal", uprof1)
            baseline_pods.append(
                _make_pod(
                    name=pod_name1,
                    workload_id=wl_id1,
                    workload_type="finetuning",
                    priority_class="normal",
                    util_profile=uprof1,
                    cpu=56,
                    memory_gi=448,
                    gpu_resource="nvidia.com/gpu",
                    gpu_count=4,
                    node_name=name,
                    target_gpu_sku="NVIDIA-A100-80GB",
                    gpu_indices="0,1,2,3",
                )
            )
            uprof2 = pick_util("infer")
            wl_id2, pod_name2, _, _ = assigner.next_ids(
                f"a100-fr{used_second}", "inference-batch", "spot-opportunistic", uprof2
            )
            baseline_pods.append(
                _make_pod(
                    name=pod_name2,
                    workload_id=wl_id2,
                    workload_type="inference-batch",
                    priority_class="spot-opportunistic",
                    util_profile=uprof2,
                    cpu=16 * used_second,
                    memory_gi=96 * used_second,
                    gpu_resource="nvidia.com/gpu",
                    gpu_count=used_second,
                    node_name=name,
                    target_gpu_sku="NVIDIA-A100-80GB",
                    gpu_indices=sec_idx,
                )
            )
        else:
            two_pods = True if scale == 1 else (idx % 3 == 0) if scale == 5 else (idx % 6 == 0)
            if two_pods:
                for g_idx in ("0,1,2,3", "4,5,6,7"):
                    uprof = pick_util("train")
                    wl_id, pod_name, _, _ = assigner.next_ids("a100-ft4", "finetuning", "high", uprof)
                    baseline_pods.append(
                        _make_pod(
                            name=pod_name,
                            workload_id=wl_id,
                            workload_type="finetuning",
                            priority_class="high",
                            util_profile=uprof,
                            cpu=56,
                            memory_gi=448,
                            gpu_resource="nvidia.com/gpu",
                            gpu_count=4,
                            node_name=name,
                            target_gpu_sku="NVIDIA-A100-80GB",
                            gpu_indices=g_idx,
                            nvlink_contiguous=True,
                        )
                    )
            else:
                uprof = pick_util("train")
                wl_id, pod_name, gang_id, gang_sz = assigner.next_ids(
                    "a100-pre8", "pretraining", "high", uprof, is_gang=True
                )
                baseline_pods.append(
                    _make_pod(
                        name=pod_name,
                        workload_id=wl_id,
                        workload_type="pretraining",
                        priority_class="high",
                        util_profile=uprof,
                        cpu=112,
                        memory_gi=896,
                        gpu_resource="nvidia.com/gpu",
                        gpu_count=8,
                        node_name=name,
                        target_gpu_sku="NVIDIA-A100-80GB",
                        gpu_indices="0,1,2,3,4,5,6,7",
                        gang_id=gang_id,
                        gang_size=gang_sz,
                    )
                )

    for p_i in range(sched_a100_count):
        scheduled_pods.append(
            _make_pod(
                name=f"wl-sched-a100-lora-01-{p_i:02d}",
                workload_id="wl-sched-a100-lora-01",
                workload_type="finetuning",
                priority_class="high",
                util_profile="compute-bound",
                cpu=48,
                memory_gi=384,
                gpu_resource="nvidia.com/gpu",
                gpu_count=4,
                node_selector={
                    "nvidia.com/gpu.product": "NVIDIA-A100-80GB",
                    "kube-sim.io/free-nvlink4-island": "true",
                },
                target_gpu_sku="NVIDIA-A100-80GB",
                nvlink_contiguous=True,
                gang_id="gang-sched-a100-01",
                gang_size=sched_a100_count,
            )
        )

    # ------------------------------------------------------------------
    # 3. A100-MIG FLEET (8 GPUs partitioned into MIG slices)
    # Invariant: 100% of 7g.80gb and 3g.40gb slices are allocated, while hundreds of 1g.10gb
    # and dozens of 2g.20gb slices remain free -> MIG_PROFILE_MISMATCH on 3g.40gb & 7g.80gb!
    # ------------------------------------------------------------------
    mig_slots = pool_slots["a100-mig"]
    for idx, (spine, rack) in enumerate(mig_slots):
        variant = "A" if idx % 3 == 0 else "B" if idx % 3 == 1 else "C"
        name = f"node-{spine}-{rack.split('-')[-1]}-mig-{idx + 1:04d}"
        node = _make_node(name=name, spine=spine, rack=rack, pool="a100-mig", mig_variant=variant)
        nodes.append(node)

        if variant == "A":
            # Capacity: 8 x 3g.40gb, 6 x 2g.20gb, 14 x 1g.10gb -> use ALL 8 x 3g.40gb, 4 x 2g.20gb, 8 x 1g.10gb
            for res, cnt, cpu_c, mem_g, pfx in [
                ("nvidia.com/mig-3g.40gb", 8, 48, 320, "mig-llm3g"),
                ("nvidia.com/mig-2g.20gb", 4, 24, 160, "mig-emb2g"),
                ("nvidia.com/mig-1g.10gb", 8, 24, 128, "mig-asr1g"),
            ]:
                uprof = pick_util("infer")
                wl_id, pod_name, _, _ = assigner.next_ids(pfx, "inference-realtime", "high", uprof)
                baseline_pods.append(
                    _make_pod(
                        name=pod_name,
                        workload_id=wl_id,
                        workload_type="inference-realtime",
                        priority_class="high",
                        util_profile=uprof,
                        cpu=cpu_c,
                        memory_gi=mem_g,
                        gpu_resource=res,
                        gpu_count=cnt,
                        node_name=name,
                        target_gpu_sku="NVIDIA-A100-80GB",
                    )
                )
        elif variant == "B":
            # Capacity: 2 x 7g.80gb, 6 x 3g.40gb, 21 x 1g.10gb -> use ALL 2 x 7g.80gb, ALL 6 x 3g.40gb, 12 x 1g.10gb
            for res, cnt, cpu_c, mem_g, pfx in [
                ("nvidia.com/mig-7g.80gb", 2, 32, 256, "mig-70b7g"),
                ("nvidia.com/mig-3g.40gb", 6, 36, 256, "mig-rag3g"),
                ("nvidia.com/mig-1g.10gb", 12, 28, 160, "mig-ocr1g"),
            ]:
                uprof = pick_util("infer")
                wl_id, pod_name, _, _ = assigner.next_ids(pfx, "inference-realtime", "normal", uprof)
                baseline_pods.append(
                    _make_pod(
                        name=pod_name,
                        workload_id=wl_id,
                        workload_type="inference-realtime",
                        priority_class="normal",
                        util_profile=uprof,
                        cpu=cpu_c,
                        memory_gi=mem_g,
                        gpu_resource=res,
                        gpu_count=cnt,
                        node_name=name,
                        target_gpu_sku="NVIDIA-A100-80GB",
                    )
                )
        else:
            # Variant C: 56 x 1g.10gb -> use 36 x 1g.10gb across 2 pods (leaves 20 x 1g.10gb free!)
            for part, cnt in enumerate((20, 16)):
                uprof = "idle-hoarder" if (part == 1 and idx % 2 == 0) else pick_util("infer")
                wtype = "notebook-interactive" if uprof == "idle-hoarder" else "inference-batch"
                wl_id, pod_name, _, _ = assigner.next_ids(f"mig-dense{part}", wtype, "normal", uprof)
                baseline_pods.append(
                    _make_pod(
                        name=pod_name,
                        workload_id=wl_id,
                        workload_type=wtype,
                        priority_class="normal",
                        util_profile=uprof,
                        cpu=36,
                        memory_gi=192,
                        gpu_resource="nvidia.com/mig-1g.10gb",
                        gpu_count=cnt,
                        node_name=name,
                        target_gpu_sku="NVIDIA-A100-80GB",
                    )
                )

    # Live kube-scheduler MIG inference workloads (1g.10gb & 2g.20gb)
    mig_sched_replicas = 12 if scale == 1 else 24
    for p_i in range(mig_sched_replicas):
        scheduled_pods.append(
            _make_pod(
                name=f"wl-sched-mig-rerank-01-{p_i:02d}",
                workload_id="wl-sched-mig-rerank-01",
                workload_type="inference-realtime",
                priority_class="normal",
                util_profile="bursty-inference",
                cpu=4,
                memory_gi=16,
                gpu_resource="nvidia.com/mig-1g.10gb",
                gpu_count=2,
                node_selector={"nvidia.com/gpu.product": "NVIDIA-A100-80GB"},
                target_gpu_sku="NVIDIA-A100-80GB",
            )
        )
    for p_i in range(6 if scale == 1 else 12):
        scheduled_pods.append(
            _make_pod(
                name=f"wl-sched-mig-embed-01-{p_i:02d}",
                workload_id="wl-sched-mig-embed-01",
                workload_type="inference-realtime",
                priority_class="high",
                util_profile="bursty-inference",
                cpu=6,
                memory_gi=24,
                gpu_resource="nvidia.com/mig-2g.20gb",
                gpu_count=1,
                node_selector={"nvidia.com/gpu.product": "NVIDIA-A100-80GB"},
                target_gpu_sku="NVIDIA-A100-80GB",
            )
        )

    # ------------------------------------------------------------------
    # 4. L40S-WHOLE FLEET (4 GPUs, dual 2-GPU NVLink bridges [0,1] & [2,3], 64c, 256Gi)
    # Invariant:
    # - ALL L40S nodes with freeGpu >= 2 (`cpu_stranded_2free`) have ONLY 2 free vCPU (<4!) and 96Gi free RAM!
    #   -> Any 2-GPU L40S pod (cpu=16, mem=32Gi) hits STRANDED_BY_CPU unambiguously!
    # - `ram_stranded_1free` nodes have 1 free GPU and 10Gi free RAM (<16Gi!).
    # - Remaining nodes have 0 or 1 free GPU (`free-nvlink2-island: "false"`).
    # ------------------------------------------------------------------
    l40s_slots = pool_slots["l40s-whole"]
    cpu_stranded_l40s_target = (36 if is_hotspot else 18) * scale
    ram_stranded_l40s_target = (20 if is_hotspot else 12) * scale
    frag_1gpu_l40s_target = (12 if is_hotspot else 10) * scale

    cpu_s_cnt = 0
    ram_s_cnt = 0
    frag_l40s_cnt = 0

    for idx, (spine, rack) in enumerate(l40s_slots):
        name = f"node-{spine}-{rack.split('-')[-1]}-l40s-{idx + 1:04d}"
        node = _make_node(
            name=name, spine=spine, rack=rack, pool="l40s-whole", free_nvlink2=False
        )
        nodes.append(node)

        if cpu_s_cnt < cpu_stranded_l40s_target:
            cpu_s_cnt += 1
            # 2 GPUs used on indices "0,2" (also splits the two 2-GPU NVLink bridges!) + 62/64 CPU used -> 2 free GPUs, 2 free vCPU, 96Gi free RAM
            wl_id1, pod_name1, _, _ = assigner.next_ids(
                "l40s-vis", "finetuning", "normal", "cpu-bottlenecked"
            )
            baseline_pods.append(
                _make_pod(
                    name=pod_name1,
                    workload_id=wl_id1,
                    workload_type="finetuning",
                    priority_class="normal",
                    util_profile="cpu-bottlenecked",
                    cpu=16,
                    memory_gi=96,
                    gpu_resource="nvidia.com/gpu",
                    gpu_count=2,
                    node_name=name,
                    target_gpu_sku="NVIDIA-L40S-48GB",
                    gpu_indices="0,2",
                )
            )
            wl_id2, pod_name2, _, _ = assigner.next_ids(
                "l40s-etl-hog", "cpu-preprocess", "normal", "cpu-etl"
            )
            baseline_pods.append(
                _make_pod(
                    name=pod_name2,
                    workload_id=wl_id2,
                    workload_type="cpu-preprocess",
                    priority_class="normal",
                    util_profile="cpu-etl",
                    cpu=46,
                    memory_gi=64,
                    node_name=name,
                    tolerate_gpu=True,
                )
            )
        elif ram_s_cnt < ram_stranded_l40s_target:
            ram_s_cnt += 1
            # 3 GPUs used, 44c used, 246Gi RAM used -> 1 free GPU, 20 free vCPU, 10Gi free RAM (<16Gi!)
            wl_id, pod_name, _, _ = assigner.next_ids(
                "l40s-kv", "inference-realtime", "high", "vram-heavy"
            )
            baseline_pods.append(
                _make_pod(
                    name=pod_name,
                    workload_id=wl_id,
                    workload_type="inference-realtime",
                    priority_class="high",
                    util_profile="vram-heavy",
                    cpu=44,
                    memory_gi=246,
                    gpu_resource="nvidia.com/gpu",
                    gpu_count=3,
                    node_name=name,
                    target_gpu_sku="NVIDIA-L40S-48GB",
                    gpu_indices="0,1,2",
                )
            )
        elif frag_l40s_cnt < frag_1gpu_l40s_target:
            frag_l40s_cnt += 1
            wl_id, pod_name, _, _ = assigner.next_ids(
                "l40s-batch3", "inference-batch", "normal", pick_util("infer")
            )
            baseline_pods.append(
                _make_pod(
                    name=pod_name,
                    workload_id=wl_id,
                    workload_type="inference-batch",
                    priority_class="normal",
                    util_profile=pick_util("infer"),
                    cpu=36,
                    memory_gi=160,
                    gpu_resource="nvidia.com/gpu",
                    gpu_count=3,
                    node_name=name,
                    target_gpu_sku="NVIDIA-L40S-48GB",
                    gpu_indices="0,1,2",
                )
            )
        else:
            # Full 4/4 L40S node
            if scale == 1:
                for g_idx in ("0,1", "2,3"):
                    uprof = pick_util("infer")
                    wl_id, pod_name, _, _ = assigner.next_ids(
                        "l40s-srv2", "inference-realtime", "high", uprof
                    )
                    baseline_pods.append(
                        _make_pod(
                            name=pod_name,
                            workload_id=wl_id,
                            workload_type="inference-realtime",
                            priority_class="high",
                            util_profile=uprof,
                            cpu=28,
                            memory_gi=112,
                            gpu_resource="nvidia.com/gpu",
                            gpu_count=2,
                            node_name=name,
                            target_gpu_sku="NVIDIA-L40S-48GB",
                            gpu_indices=g_idx,
                        )
                    )
            else:
                uprof = pick_util("infer")
                wl_id, pod_name, _, _ = assigner.next_ids(
                    "l40s-srv4", "inference-realtime", "high", uprof
                )
                baseline_pods.append(
                    _make_pod(
                        name=pod_name,
                        workload_id=wl_id,
                        workload_type="inference-realtime",
                        priority_class="high",
                        util_profile=uprof,
                        cpu=56,
                        memory_gi=224,
                        gpu_resource="nvidia.com/gpu",
                        gpu_count=4,
                        node_name=name,
                        target_gpu_sku="NVIDIA-L40S-48GB",
                        gpu_indices="0,1,2,3",
                    )
                )

    # ------------------------------------------------------------------
    # 5. L4-SHARED FLEET (2 GPUs x 4 time-slices = 8 nvidia.com/gpu.shared, 32c, 128Gi)
    # Invariant after Step 8:
    # - `4` nodes (scale=1) / `8` (scale>=5) have 4 free shared slots filled live by kube-scheduler notebooks!
    # - `12` nodes (fixed even at scale? Let's keep `12` nodes with 1 free slot = 12 free slots total so
    #   a 1x4-shared pod hits FRAGMENTED_GPU and a 10x2-shared=20 pod hits INSUFFICIENT_TOTAL_GPU!)
    # ------------------------------------------------------------------
    l4_slots = pool_slots["l4-shared"]
    sched_l4_nodes = 4 if scale == 1 else 8
    one_free_l4_nodes = 12

    for idx, (spine, rack) in enumerate(l4_slots):
        name = f"node-{spine}-{rack.split('-')[-1]}-l4s-{idx + 1:04d}"
        node = _make_node(name=name, spine=spine, rack=rack, pool="l4-shared")
        nodes.append(node)

        if idx < sched_l4_nodes:
            # 4/8 shared slots used -> leaves 4 slots for 2 live-scheduled 2-slot notebook pods!
            wl_id, pod_name, _, _ = assigner.next_ids(
                "l4-nb-base", "notebook-interactive", "normal", "idle-hoarder"
            )
            baseline_pods.append(
                _make_pod(
                    name=pod_name,
                    workload_id=wl_id,
                    workload_type="notebook-interactive",
                    priority_class="normal",
                    util_profile="idle-hoarder",
                    cpu=12,
                    memory_gi=48,
                    gpu_resource="nvidia.com/gpu.shared",
                    gpu_count=4,
                    node_name=name,
                    target_gpu_sku="NVIDIA-L4-24GB",
                )
            )
        elif idx < sched_l4_nodes + one_free_l4_nodes:
            # 7/8 shared slots used -> leaves exactly 1 free shared slot per node (12 cluster-wide!)
            for s_cnt, wtype, uprof in [
                (4, "notebook-interactive", "idle-hoarder"),
                (3, "inference-realtime", "bursty-inference"),
            ]:
                wl_id, pod_name, _, _ = assigner.next_ids(f"l4-mix{s_cnt}", wtype, "normal", uprof)
                baseline_pods.append(
                    _make_pod(
                        name=pod_name,
                        workload_id=wl_id,
                        workload_type=wtype,
                        priority_class="normal",
                        util_profile=uprof,
                        cpu=12,
                        memory_gi=48,
                        gpu_resource="nvidia.com/gpu.shared",
                        gpu_count=s_cnt,
                        node_name=name,
                        target_gpu_sku="NVIDIA-L4-24GB",
                    )
                )
        else:
            # 8/8 shared slots used
            two_pods = idx % 2 == 0 if scale == 1 else idx % 4 == 0
            if two_pods:
                for half in range(2):
                    uprof = "idle-hoarder" if half == 0 else "bursty-inference"
                    wtype = "notebook-interactive" if half == 0 else "inference-batch"
                    wl_id, pod_name, _, _ = assigner.next_ids("l4-nb4", wtype, "normal", uprof)
                    baseline_pods.append(
                        _make_pod(
                            name=pod_name,
                            workload_id=wl_id,
                            workload_type=wtype,
                            priority_class="normal",
                            util_profile=uprof,
                            cpu=14,
                            memory_gi=56,
                            gpu_resource="nvidia.com/gpu.shared",
                            gpu_count=4,
                            node_name=name,
                            target_gpu_sku="NVIDIA-L4-24GB",
                        )
                    )
            else:
                wl_id, pod_name, _, _ = assigner.next_ids(
                    "l4-mps8", "inference-batch", "spot-opportunistic", "bursty-inference"
                )
                baseline_pods.append(
                    _make_pod(
                        name=pod_name,
                        workload_id=wl_id,
                        workload_type="inference-batch",
                        priority_class="spot-opportunistic",
                        util_profile="bursty-inference",
                        cpu=28,
                        memory_gi=112,
                        gpu_resource="nvidia.com/gpu.shared",
                        gpu_count=8,
                        node_name=name,
                        target_gpu_sku="NVIDIA-L4-24GB",
                    )
                )

    for p_i in range(sched_l4_nodes * 2):
        scheduled_pods.append(
            _make_pod(
                name=f"wl-sched-l4-jupyter-01-{p_i:02d}",
                workload_id="wl-sched-l4-jupyter-01",
                workload_type="notebook-interactive",
                priority_class="normal",
                util_profile="idle-hoarder",
                cpu=6,
                memory_gi=24,
                gpu_resource="nvidia.com/gpu.shared",
                gpu_count=2,
                node_selector={"nvidia.com/gpu.product": "NVIDIA-L4-24GB"},
                target_gpu_sku="NVIDIA-L4-24GB",
            )
        )

    # ------------------------------------------------------------------
    # 6. CPU-STANDARD FLEET (128c, 512Gi, 0 GPUs)
    # ------------------------------------------------------------------
    cpu_slots = pool_slots["cpu-standard"]
    open_cpu_nodes = 10 if scale == 1 else 20
    for idx, (spine, rack) in enumerate(cpu_slots):
        name = f"node-{spine}-{rack.split('-')[-1]}-cpu-{idx + 1:04d}"
        node = _make_node(name=name, spine=spine, rack=rack, pool="cpu-standard")
        nodes.append(node)

        if idx < open_cpu_nodes:
            wl_id, pod_name, _, _ = assigner.next_ids(
                "cpu-ingest", "cpu-preprocess", "normal", "cpu-etl"
            )
            baseline_pods.append(
                _make_pod(
                    name=pod_name,
                    workload_id=wl_id,
                    workload_type="cpu-preprocess",
                    priority_class="normal",
                    util_profile="cpu-etl",
                    cpu=48,
                    memory_gi=192,
                    node_name=name,
                )
            )
        else:
            wl_id, pod_name, _, _ = assigner.next_ids(
                "cpu-tokenize", "cpu-preprocess", "normal", "cpu-etl"
            )
            baseline_pods.append(
                _make_pod(
                    name=pod_name,
                    workload_id=wl_id,
                    workload_type="cpu-preprocess",
                    priority_class="normal",
                    util_profile="cpu-etl",
                    cpu=104,
                    memory_gi=416,
                    node_name=name,
                )
            )

    for p_i in range(open_cpu_nodes):
        scheduled_pods.append(
            _make_pod(
                name=f"wl-sched-cpu-dataloader-01-{p_i:02d}",
                workload_id="wl-sched-cpu-dataloader-01",
                workload_type="cpu-preprocess",
                priority_class="normal",
                util_profile="cpu-etl",
                cpu=32,
                memory_gi=128,
                node_selector={"kube-sim.io/node-pool": "cpu-standard"},
            )
        )

    # Reconcile exact gang-size on baseline Running gangs so gang-size == actual pod count
    gang_counts: dict[str, int] = {}
    for pod in baseline_pods:
        gid = pod["metadata"]["labels"].get("kube-sim.io/gang-id")
        if gid:
            gang_counts[gid] = gang_counts.get(gid, 0) + 1
    for pod in baseline_pods:
        lbls = pod["metadata"]["labels"]
        gid = lbls.get("kube-sim.io/gang-id")
        if gid:
            cnt = gang_counts[gid]
            if cnt <= 1:
                lbls.pop("kube-sim.io/gang-id", None)
                lbls.pop("kube-sim.io/gang-size", None)
            else:
                lbls["kube-sim.io/gang-size"] = str(cnt)

    # Sort nodes deterministically by (spine, rack, name) matching ARCHITECTURE.md
    nodes.sort(key=lambda n: (n.spine, n.rack, n.name))

    # Find an actual H100 rack on spine-00 for the single-rack topology mismatch workload
    s00_h100_rack = next(
        n.rack for n in nodes if n.pool == "h100-whole" and n.spine == "spine-00"
    )

    # ------------------------------------------------------------------
    # 7. PENDING GANG WORKLOADS (the strategy driver selects the admission policy)
    # ------------------------------------------------------------------
    pending_gang_pods: list[dict[str, Any]] = []
    gang_defs = [
        ("wl-gang-llama4-405b-pretrain", "pretraining", "critical", "compute-bound", "NVIDIA-H100-80GB", 4 if is_hotspot else 8, 8, 128, 1024),
        ("wl-gang-deepseek-moe-train", "pretraining", "high", "compute-bound", "NVIDIA-H100-80GB", 6, 8, 128, 1024),
        ("wl-gang-qwen72b-rlhf", "finetuning", "high", "vram-heavy", "NVIDIA-A100-80GB", 4, 8, 96, 768),
        ("wl-gang-mixtral-dpo", "finetuning", "normal", "compute-bound", "NVIDIA-A100-80GB", 4, 4, 48, 384),
        ("wl-gang-wan-video-dit", "pretraining", "high", "compute-bound", "NVIDIA-H100-80GB", 4, 8, 128, 1024),
        ("wl-gang-cosmos-worldmodel", "pretraining", "normal", "vram-heavy", "NVIDIA-L40S-48GB", 4, 4, 48, 192),
    ]
    if is_hotspot or scale >= 5:
        gang_defs.extend(
            [
                ("wl-gang-multimodal-vit-xl", "pretraining", "high", "compute-bound", "NVIDIA-H100-80GB", 8, 8, 128, 1024),
                ("wl-gang-codellama-sft", "finetuning", "normal", "compute-bound", "NVIDIA-A100-80GB", 4, 8, 96, 768),
            ]
        )
    if scale == 10:
        for extra_i in range(1, 5):
            gang_defs.append(
                (
                    f"wl-gang-frontier-scale-{extra_i:02d}",
                    "pretraining",
                    "high",
                    "compute-bound",
                    "NVIDIA-H100-80GB",
                    6,
                    8,
                    128,
                    1024,
                )
            )

    for wl_id, wtype, prio, uprof, sku, g_size, gpus_per_pod, cpu_c, mem_g in gang_defs:
        gang_id = wl_id.replace("wl-", "")
        selector = {"nvidia.com/gpu.product": sku}
        if is_hotspot and wl_id == "wl-gang-llama4-405b-pretrain":
            selector["kube-sim.io/spine"] = "spine-00"
            selector["topology.kubernetes.io/rack"] = comparison_rack
        for p_i in range(g_size):
            pending_gang_pods.append(
                _make_pod(
                    name=f"{wl_id}-{p_i:02d}",
                    workload_id=wl_id,
                    workload_type=wtype,
                    priority_class=prio,
                    util_profile=uprof,
                    cpu=cpu_c,
                    memory_gi=mem_g,
                    gpu_resource="nvidia.com/gpu",
                    gpu_count=gpus_per_pod,
                    node_selector=selector,
                    target_gpu_sku=sku,
                    gang_id=gang_id,
                    gang_size=g_size,
                )
            )

    # ------------------------------------------------------------------
    # 8. UNSCHEDULABLE WORKLOADS (Evaluated live by real kube-scheduler!)
    # Covers ALL 5 pathology archetypes & all WP-B FailureCategories:
    #   1) FRAGMENTED_GPU
    #   2) NVLINK_DOMAIN_SPLIT
    #   3) STRANDED_BY_CPU & STRANDED_BY_RAM
    #   4) MIG_PROFILE_MISMATCH
    #   5) TOPOLOGY_RACK_MISMATCH & INSUFFICIENT_TOTAL_GPU
    # ------------------------------------------------------------------
    unsched_pods: list[dict[str, Any]] = []

    def add_unsched_workload(
        *,
        wl_id: str,
        wtype: str,
        prio: str,
        uprof: str,
        replicas: int,
        cpu: int,
        mem_gi: int,
        gpu_res: str,
        gpu_cnt: int,
        sku: str | None = None,
        extra_selector: dict[str, str] | None = None,
        nvlink_contig: bool = False,
        is_gang: bool = False,
        rack_affinity: bool = False,
    ) -> None:
        sel: dict[str, str] = {}
        if sku:
            sel["nvidia.com/gpu.product"] = sku
        if extra_selector:
            sel.update(extra_selector)
        gang_id = f"gang-{wl_id.removeprefix('wl-')}" if is_gang else None
        for r_i in range(replicas):
            unsched_pods.append(
                _make_pod(
                    name=f"{wl_id}-{r_i:02d}",
                    workload_id=wl_id,
                    workload_type=wtype,
                    priority_class=prio,
                    util_profile=uprof,
                    cpu=cpu,
                    memory_gi=mem_gi,
                    gpu_resource=gpu_res,
                    gpu_count=gpu_cnt,
                    node_selector=sel if sel else None,
                    target_gpu_sku=sku,
                    nvlink_contiguous=nvlink_contig,
                    gang_id=gang_id,
                    gang_size=replicas if is_gang else None,
                    rack_affinity_workload=wl_id if rack_affinity else None,
                )
            )

    mult = 2 if scale == 10 else 1
    if is_hotspot:
        frag_repeats = 9
    elif scale == 5:
        frag_repeats = 8
    elif scale == 10:
        frag_repeats = 14
    else:
        frag_repeats = 6

    # (1) FRAGMENTED_GPU workloads (hundreds of free GPUs scattered 1-4/node, 0 nodes fit perPodGpuRequest!)
    frag_templates = [
        ("wl-unsched-frag-h100-8gpu", "pretraining", "critical", "compute-bound", 2, 64, 512, "nvidia.com/gpu", 8, "NVIDIA-H100-80GB", True),
        ("wl-unsched-frag-h100-6gpu", "finetuning", "high", "compute-bound", 1, 48, 384, "nvidia.com/gpu", 6, "NVIDIA-H100-80GB", False),
        ("wl-unsched-frag-a100-8gpu", "pretraining", "high", "compute-bound", 2, 64, 512, "nvidia.com/gpu", 8, "NVIDIA-A100-80GB", True),
        ("wl-unsched-frag-l40s-4gpu", "finetuning", "normal", "vram-heavy", 2, 24, 96, "nvidia.com/gpu", 4, "NVIDIA-L40S-48GB", False),
        ("wl-unsched-frag-any-8gpu", "finetuning", "normal", "compute-bound", 1, 48, 256, "nvidia.com/gpu", 8, None, False),
        ("wl-unsched-frag-l4shared-4slot", "inference-batch", "normal", "bursty-inference", 2, 8, 32, "nvidia.com/gpu.shared", 4, "NVIDIA-L4-24GB", False),
    ]
    for i in range(frag_repeats):
        base = frag_templates[i % len(frag_templates)]
        suffix = f"-{i + 1:02d}"
        add_unsched_workload(
            wl_id=f"{base[0]}{suffix}",
            wtype=base[1],
            prio=base[2],
            uprof=base[3],
            replicas=base[4],
            cpu=base[5],
            mem_gi=base[6],
            gpu_res=base[7],
            gpu_cnt=base[8],
            sku=base[9],
            is_gang=base[10],
        )

    # (2) NVLINK_DOMAIN_SPLIT workloads (4 free A100 GPUs exist on 12+ nodes, split 2+2 across NVLink islands!)
    nvlink_count = 6 if is_hotspot else 4 * mult
    for i in range(nvlink_count):
        if i % 4 == 3:
            # L40S 2-GPU single NVLink bridge contiguous requirement (18+ L40S nodes have 2 free GPUs on "0,2" -> split 1+1!)
            # Wait: on L40S those 2-free-GPU nodes ALSO have 2 free CPU; keep A100 4-GPU as clean pure NVLINK_DOMAIN_SPLIT!
            pass
        add_unsched_workload(
            wl_id=f"wl-unsched-nvlink-a100-isl4-{i + 1:02d}",
            wtype="finetuning" if i % 2 == 0 else "pretraining",
            prio="high",
            uprof="compute-bound",
            replicas=2 if i % 2 == 0 else 1,
            cpu=32,
            mem_gi=256,
            gpu_res="nvidia.com/gpu",
            gpu_cnt=4,
            sku="NVIDIA-A100-80GB",
            extra_selector={"kube-sim.io/free-nvlink4-island": "true"},
            nvlink_contig=True,
            is_gang=(i % 2 == 0),
        )

    # (3a) STRANDED_BY_CPU workloads (18+ L40S nodes have 2 free GPUs & 96Gi free RAM, but only 2 free vCPU!)
    cpu_strand_count = 6 if is_hotspot else 4 * mult
    for i in range(cpu_strand_count):
        add_unsched_workload(
            wl_id=f"wl-unsched-cpustrand-l40s-{i + 1:02d}",
            wtype="finetuning" if i % 2 == 0 else "inference-realtime",
            prio="high" if i == 0 else "normal",
            uprof="cpu-bottlenecked",
            replicas=2 if i % 2 == 0 else 1,
            cpu=16,
            mem_gi=32,
            gpu_res="nvidia.com/gpu",
            gpu_cnt=2,
            sku="NVIDIA-L40S-48GB",
        )

    # (3b) STRANDED_BY_RAM workloads (8+ H100 nodes have 4 free GPUs & 64 free vCPU, but only 12Gi free RAM!)
    ram_strand_count = 4 if is_hotspot else 3 * mult
    for i in range(ram_strand_count):
        add_unsched_workload(
            wl_id=f"wl-unsched-ramstrand-h100-{i + 1:02d}",
            wtype="pretraining" if i == 0 else "finetuning",
            prio="high",
            uprof="vram-heavy",
            replicas=2 if i == 0 else 1,
            cpu=32,
            mem_gi=256,
            gpu_res="nvidia.com/gpu",
            gpu_cnt=4,
            sku="NVIDIA-H100-80GB",
        )

    # (4) MIG_PROFILE_MISMATCH workloads (0 free 3g.40gb & 7g.80gb slices while ~800+ 1g.10gb slices sit free!)
    mig_mismatch_count = 5 if is_hotspot else 4 * mult
    for i in range(mig_mismatch_count):
        prof = "nvidia.com/mig-7g.80gb" if i % 2 == 1 else "nvidia.com/mig-3g.40gb"
        tag = "7g80gb" if i % 2 == 1 else "3g40gb"
        add_unsched_workload(
            wl_id=f"wl-unsched-mig-{tag}-{i + 1:02d}",
            wtype="inference-realtime",
            prio="high" if i < 2 else "normal",
            uprof="bursty-inference",
            replicas=2,
            cpu=8,
            mem_gi=32,
            gpu_res=prof,
            gpu_cnt=1,
            sku="NVIDIA-A100-80GB",
        )

    # (5a) TOPOLOGY_RACK_MISMATCH workloads (spine-00 & single-rack H100 3-GPU pods; spine-01+ has 12+ fitting nodes!)
    topo_count = 3 if is_hotspot else 2 * mult
    for i in range(topo_count):
        if i % 2 == 0:
            add_unsched_workload(
                wl_id=f"wl-unsched-topo-spine00-{i + 1:02d}",
                wtype="pretraining",
                prio="high",
                uprof="compute-bound",
                replicas=2,
                cpu=24,
                mem_gi=128,
                gpu_res="nvidia.com/gpu",
                gpu_cnt=3,
                sku="NVIDIA-H100-80GB",
                extra_selector={"kube-sim.io/spine": "spine-00"},
                is_gang=True,
            )
        else:
            add_unsched_workload(
                wl_id=f"wl-unsched-topo-rack-coloc-{i + 1:02d}",
                wtype="finetuning",
                prio="high",
                uprof="compute-bound",
                replicas=2,
                cpu=24,
                mem_gi=128,
                gpu_res="nvidia.com/gpu",
                gpu_cnt=3,
                sku="NVIDIA-H100-80GB",
                extra_selector={"topology.kubernetes.io/rack": s00_h100_rack},
                is_gang=True,
                rack_affinity=True,
            )

    # (5b) INSUFFICIENT_TOTAL_GPU workloads (total requested SKU GPUs > total cluster-wide free GPUs of that SKU!)
    # Free H100 GPUs is ~110 * scale (or ~192 in hotspot); 28 * scale pods x 8 GPUs = 224 * scale > free H100 GPUs!
    exhaust_count = 3 if is_hotspot else 2 * mult
    for i in range(exhaust_count):
        if i % 2 == 0:
            add_unsched_workload(
                wl_id=f"wl-unsched-exhaust-h100-fleet-{i + 1:02d}",
                wtype="pretraining",
                prio="critical",
                uprof="compute-bound",
                replicas=28 * scale,
                cpu=64,
                mem_gi=512,
                gpu_res="nvidia.com/gpu",
                gpu_cnt=8,
                sku="NVIDIA-H100-80GB",
                is_gang=True,
            )
        else:
            # Free L4 shared slots across entire cluster is strictly 12; 10 pods x 2 slots = 20 > 12!
            add_unsched_workload(
                wl_id=f"wl-unsched-exhaust-l4-sweep-{i + 1:02d}",
                wtype="inference-batch",
                prio="spot-opportunistic",
                uprof="bursty-inference",
                replicas=10,
                cpu=6,
                mem_gi=24,
                gpu_res="nvidia.com/gpu.shared",
                gpu_cnt=2,
                sku="NVIDIA-L4-24GB",
            )

    running_wls = {
        p["metadata"]["labels"]["kube-sim.io/workload-id"]
        for p in baseline_pods + scheduled_pods
    }
    pending_wls = {
        p["metadata"]["labels"]["kube-sim.io/workload-id"] for p in pending_gang_pods
    }
    unsched_wls = {
        p["metadata"]["labels"]["kube-sim.io/workload-id"] for p in unsched_pods
    }

    summary = {
        "preset": preset_id,
        "nodes": len(nodes),
        "pools": pool_counts,
        "baseline_running_pods": len(baseline_pods),
        "scheduled_running_pods": len(scheduled_pods),
        "total_running_pods": len(baseline_pods) + len(scheduled_pods),
        "running_workloads": len(running_wls),
        "pending_pods": len(pending_gang_pods),
        "pending_workloads": len(pending_wls),
        "unschedulable_pods": len(unsched_pods),
        "unschedulable_workloads": len(unsched_wls),
    }

    return ScenarioPlan(
        preset_id=preset_id,
        nodes=nodes,
        baseline_running_pods=baseline_pods,
        scheduled_running_pods=scheduled_pods,
        post_schedule_false_island_nodes=post_schedule_false_island_nodes,
        pending_gang_pods=pending_gang_pods,
        unschedulable_pods=unsched_pods,
        summary=summary,
    )
