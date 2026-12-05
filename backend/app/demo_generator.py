"""Deterministic synthetic Kubernetes Node & Pod generator for demo fallback and scale tests."""

from __future__ import annotations

import json
from typing import Any

from app.config import WORKLOAD_NAMESPACE


def _make_raw_node(
    *,
    name: str,
    spine: str,
    rack: str,
    node_pool: str,
    network_tier: str,
    cpu: str,
    memory: str,
    gpu_product: str,
    gpu_memory: str,
    gpu_count: int,
    gpu_mode: str,
    mig_strategy: str,
    nvlink_domain_size: int,
    hourly_cost: str,
    ext_resources: dict[str, str],
    annotations: dict[str, str] | None = None,
    extra_labels: dict[str, str] | None = None,
) -> dict[str, Any]:
    labels: dict[str, str] = {
        "kubernetes.io/os": "linux",
        "kubernetes.io/arch": "amd64",
        "kubernetes.io/hostname": name,
        "topology.kubernetes.io/zone": "us-sim-1a",
        "kube-sim.io/spine": spine,
        "topology.kubernetes.io/rack": rack,
        "kube-sim.io/node-pool": node_pool,
        "kube-sim.io/network-tier": network_tier,
        "nvidia.com/gpu.present": "true" if gpu_count > 0 else "false",
        "nvidia.com/gpu.product": gpu_product,
        "nvidia.com/gpu.memory": gpu_memory,
        "nvidia.com/gpu.count": str(gpu_count),
        "kube-sim.io/gpu-mode": gpu_mode,
        "nvidia.com/mig.strategy": mig_strategy,
        "kube-sim.io/nvlink-domain-size": str(nvlink_domain_size),
        "kube-sim.io/hourly-cost-usd": hourly_cost,
    }
    if extra_labels:
        labels.update(extra_labels)

    ann = {"kwok.x-k8s.io/node": "fake"}
    if annotations:
        ann.update(annotations)

    cap = {"cpu": cpu, "memory": memory, "pods": "110", **ext_resources}
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {
            "name": name,
            "labels": labels,
            "annotations": ann,
        },
        "spec": {},
        "status": {
            "capacity": cap,
            "allocatable": dict(cap),
            "conditions": [{"type": "Ready", "status": "True"}],
        },
    }


def _make_raw_pod(
    *,
    name: str,
    workload_id: str,
    workload_type: str,
    priority_class: str,
    util_profile: str,
    cpu_req: str,
    mem_req: str,
    gpu_res_key: str | None = None,
    gpu_req: int = 0,
    node_name: str | None = None,
    gpu_indices: str | None = None,
    nvlink_contiguous: bool = False,
    target_gpu_sku: str | None = None,
    node_selector: dict[str, str] | None = None,
    gang_id: str | None = None,
    gang_size: int | None = None,
    scheduling_gated: bool = False,
    unschedulable_msg: str | None = None,
    require_same_rack: bool = False,
    created_ts: str = "2026-12-05T08:00:00Z",
) -> dict[str, Any]:
    labels: dict[str, str] = {
        "kube-sim.io/workload-id": workload_id,
        "kube-sim.io/workload-type": workload_type,
        "kube-sim.io/priority-class": priority_class,
    }
    if gang_id:
        labels["kube-sim.io/gang-id"] = gang_id
    if gang_size is not None:
        labels["kube-sim.io/gang-size"] = str(gang_size)

    annotations: dict[str, str] = {"kube-sim.io/util-profile": util_profile}
    if gpu_indices:
        annotations["kube-sim.io/gpu-indices"] = gpu_indices
    if nvlink_contiguous:
        annotations["kube-sim.io/nvlink-contiguous"] = "true"
    if target_gpu_sku:
        annotations["kube-sim.io/target-gpu-sku"] = target_gpu_sku
    if require_same_rack:
        annotations["kube-sim.io/require-same-rack"] = "true"

    reqs: dict[str, str] = {"cpu": cpu_req, "memory": mem_req}
    if gpu_res_key and gpu_req > 0:
        reqs[gpu_res_key] = str(gpu_req)

    spec: dict[str, Any] = {
        "containers": [
            {
                "name": "main",
                "image": "registry.k8s.io/pause:3.9",
                "resources": {"requests": reqs, "limits": dict(reqs)},
            }
        ]
    }
    if node_name:
        spec["nodeName"] = node_name
    if node_selector:
        spec["nodeSelector"] = node_selector
    if scheduling_gated:
        spec["schedulingGates"] = [{"name": "kube-sim.io/gang-quorum"}]

    if node_name:
        status: dict[str, Any] = {
            "phase": "Running",
            "conditions": [{"type": "PodScheduled", "status": "True"}],
        }
    elif scheduling_gated:
        status = {
            "phase": "Pending",
            "conditions": [
                {
                    "type": "PodScheduled",
                    "status": "False",
                    "reason": "SchedulingGated",
                    "message": "Scheduling is blocked by gate kube-sim.io/gang-quorum",
                }
            ],
        }
    elif unschedulable_msg:
        status = {
            "phase": "Pending",
            "conditions": [
                {
                    "type": "PodScheduled",
                    "status": "False",
                    "reason": "Unschedulable",
                    "message": unschedulable_msg,
                }
            ],
        }
    else:
        status = {"phase": "Pending", "conditions": []}

    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "namespace": WORKLOAD_NAMESPACE,
            "creationTimestamp": created_ts,
            "labels": labels,
            "annotations": annotations,
        },
        "spec": spec,
        "status": status,
    }


def generate_synthetic_cluster(
    preset_id: str = "default-500",
    override_node_count: int | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Generate deterministic raw K8s Node and Pod dicts matching ARCHITECTURE.md presets."""
    if override_node_count is not None:
        total_nodes = max(12, override_node_count)
    elif preset_id == "stress-5000":
        total_nodes = 5000
    elif preset_id == "stress-2500":
        total_nodes = 2500
    else:
        total_nodes = 500

    is_hotspot = preset_id == "fragmented-hotspot"

    if total_nodes >= 5000:
        num_spines, racks_per_spine = 10, 13
    elif total_nodes >= 2500:
        num_spines, racks_per_spine = 8, 8
    else:
        num_spines, racks_per_spine = 4, 5

    # Pool ratios matching default-500 (120/500, 100/500, 80/500, 80/500, 60/500, 60/500)
    n_h100 = round(total_nodes * 0.24)
    n_a100 = round(total_nodes * 0.20)
    n_mig = round(total_nodes * 0.16)
    n_l40s = round(total_nodes * 0.16)
    n_l4 = round(total_nodes * 0.12)
    n_cpu = max(0, total_nodes - (n_h100 + n_a100 + n_mig + n_l40s + n_l4))

    pool_plan = (
        [("h100-whole", n_h100)]
        + [("a100-whole", n_a100)]
        + [("a100-mig", n_mig)]
        + [("l40s-whole", n_l40s)]
        + [("l4-shared", n_l4)]
        + [("cpu-standard", n_cpu)]
    )

    mig_layout_list = [
        {"gpu": 0, "slices": ["7g.80gb"]},
        {"gpu": 1, "slices": ["7g.80gb"]},
        {"gpu": 2, "slices": ["3g.40gb", "3g.40gb"]},
        {"gpu": 3, "slices": ["3g.40gb", "3g.40gb"]},
        {"gpu": 4, "slices": ["3g.40gb", "3g.40gb"]},
        {"gpu": 5, "slices": ["2g.20gb", "2g.20gb", "2g.20gb"]},
        {"gpu": 6, "slices": ["2g.20gb", "2g.20gb", "2g.20gb"]},
        {"gpu": 7, "slices": ["1g.10gb"] * 7},
    ]
    mig_layout_json = json.dumps(mig_layout_list, separators=(",", ":"))
    mig_ext = {
        "nvidia.com/mig-7g.80gb": "2",
        "nvidia.com/mig-3g.40gb": "6",
        "nvidia.com/mig-2g.20gb": "6",
        "nvidia.com/mig-1g.10gb": "7",
    }

    raw_nodes: dict[str, dict[str, Any]] = {}
    raw_pods: dict[str, dict[str, Any]] = {}

    total_racks = num_spines * racks_per_spine
    node_idx = 0

    for pool_name, count in pool_plan:
        for local_i in range(count):
            rack_global = node_idx % total_racks
            s_idx = rack_global // racks_per_spine
            r_idx = rack_global % racks_per_spine
            spine = f"spine-{s_idx:02d}"
            rack = f"rack-s{s_idx:02d}-r{r_idx:02d}"
            short_pool = "mig" if pool_name == "a100-mig" else pool_name.split("-")[0]
            name = f"n-{short_pool}-{local_i:04d}"
            node_idx += 1

            if pool_name == "h100-whole":
                raw_nodes[name] = _make_raw_node(
                    name=name,
                    spine=spine,
                    rack=rack,
                    node_pool=pool_name,
                    network_tier="infiniband-ndr",
                    cpu="192",
                    memory="1536Gi",
                    gpu_product="NVIDIA-H100-80GB",
                    gpu_memory="81920",
                    gpu_count=8,
                    gpu_mode="whole",
                    mig_strategy="none",
                    nvlink_domain_size=8,
                    hourly_cost="32.80",
                    ext_resources={"nvidia.com/gpu": "8"},
                )
                # Populate realistic running pods leaving scattered 1-2 GPU holes (no full 8-GPU empty node)
                if is_hotspot or local_i % 3 != 0:
                    p1 = f"pod-h100-{local_i:04d}-a"
                    raw_pods[p1] = _make_raw_pod(
                        name=p1,
                        workload_id=f"wl-h100-train-{local_i // 4:03d}",
                        workload_type="pretraining",
                        priority_class="high",
                        util_profile="idle-hoarder" if (is_hotspot and local_i % 2 == 0) else "compute-bound",
                        cpu_req="96",
                        mem_req="768Gi",
                        gpu_res_key="nvidia.com/gpu",
                        gpu_req=6 if (is_hotspot or local_i % 2 == 0) else 7,
                        node_name=name,
                        target_gpu_sku="NVIDIA-H100-80GB",
                    )
                else:
                    p1 = f"pod-h100-full-{local_i:04d}"
                    raw_pods[p1] = _make_raw_pod(
                        name=p1,
                        workload_id=f"wl-h100-full-{local_i // 4:03d}",
                        workload_type="pretraining",
                        priority_class="critical",
                        util_profile="compute-bound" if local_i % 6 != 0 else "idle-hoarder",
                        cpu_req="160",
                        mem_req="1280Gi",
                        gpu_res_key="nvidia.com/gpu",
                        gpu_req=8,
                        node_name=name,
                        target_gpu_sku="NVIDIA-H100-80GB",
                    )

            elif pool_name == "a100-whole":
                is_split_node = local_i % 2 == 0
                raw_nodes[name] = _make_raw_node(
                    name=name,
                    spine=spine,
                    rack=rack,
                    node_pool=pool_name,
                    network_tier="infiniband-ndr",
                    cpu="128",
                    memory="1024Gi",
                    gpu_product="NVIDIA-A100-80GB",
                    gpu_memory="81920",
                    gpu_count=8,
                    gpu_mode="whole",
                    mig_strategy="none",
                    nvlink_domain_size=4,
                    hourly_cost="19.20",
                    ext_resources={"nvidia.com/gpu": "8"},
                    extra_labels={"kube-sim.io/free-nvlink4-island": "false"},
                )
                if is_split_node:
                    # Allocate GPUs 0,1 (island 0) and 4,5 (island 1), leaving 2+2 split!
                    p_split = f"pod-a100-split-{local_i:04d}"
                    raw_pods[p_split] = _make_raw_pod(
                        name=p_split,
                        workload_id=f"wl-a100-ft-{local_i // 4:03d}",
                        workload_type="finetuning",
                        priority_class="normal",
                        util_profile="vram-heavy" if local_i % 4 == 0 else "cpu-bottlenecked",
                        cpu_req="64",
                        mem_req="512Gi",
                        gpu_res_key="nvidia.com/gpu",
                        gpu_req=4,
                        gpu_indices="0,1,4,5",
                        node_name=name,
                        target_gpu_sku="NVIDIA-A100-80GB",
                    )
                else:
                    p_full = f"pod-a100-pack-{local_i:04d}"
                    raw_pods[p_full] = _make_raw_pod(
                        name=p_full,
                        workload_id=f"wl-a100-train-{local_i // 4:03d}",
                        workload_type="pretraining",
                        priority_class="high",
                        util_profile="compute-bound",
                        cpu_req="96",
                        mem_req="768Gi",
                        gpu_res_key="nvidia.com/gpu",
                        gpu_req=6,
                        node_name=name,
                        target_gpu_sku="NVIDIA-A100-80GB",
                    )

            elif pool_name == "a100-mig":
                raw_nodes[name] = _make_raw_node(
                    name=name,
                    spine=spine,
                    rack=rack,
                    node_pool=pool_name,
                    network_tier="roce-400g",
                    cpu="128",
                    memory="1024Gi",
                    gpu_product="NVIDIA-A100-80GB",
                    gpu_memory="81920",
                    gpu_count=8,
                    gpu_mode="mig",
                    mig_strategy="mixed",
                    nvlink_domain_size=1,
                    hourly_cost="19.20",
                    ext_resources=mig_ext,
                    annotations={"kube-sim.io/mig-layout": mig_layout_json},
                )
                # Occupy all 6 of the 3g.40gb slices so 3g.40gb requests trigger MIG_PROFILE_MISMATCH
                for s_i in range(3):
                    pm = f"pod-mig3g-{local_i:04d}-{s_i}"
                    raw_pods[pm] = _make_raw_pod(
                        name=pm,
                        workload_id=f"wl-mig-inf-{local_i // 5:03d}",
                        workload_type="inference-realtime",
                        priority_class="high",
                        util_profile="bursty-inference",
                        cpu_req="16",
                        mem_req="96Gi",
                        gpu_res_key="nvidia.com/mig-3g.40gb",
                        gpu_req=2,
                        node_name=name,
                        target_gpu_sku="NVIDIA-A100-80GB",
                    )
                pn = f"pod-mig1g-{local_i:04d}"
                raw_pods[pn] = _make_raw_pod(
                    name=pn,
                    workload_id=f"wl-mig-nb-{local_i // 6:03d}",
                    workload_type="notebook-interactive",
                    priority_class="spot-opportunistic",
                    util_profile="idle-hoarder",
                    cpu_req="16",
                    mem_req="64Gi",
                    gpu_res_key="nvidia.com/mig-1g.10gb",
                    gpu_req=4,
                    node_name=name,
                    target_gpu_sku="NVIDIA-A100-80GB",
                )

            elif pool_name == "l40s-whole":
                raw_nodes[name] = _make_raw_node(
                    name=name,
                    spine=spine,
                    rack=rack,
                    node_pool=pool_name,
                    network_tier="roce-400g",
                    cpu="64",
                    memory="256Gi",
                    gpu_product="NVIDIA-L40S-48GB",
                    gpu_memory="49152",
                    gpu_count=4,
                    gpu_mode="whole",
                    mig_strategy="none",
                    nvlink_domain_size=2,
                    hourly_cost="7.60",
                    ext_resources={"nvidia.com/gpu": "4"},
                )
                # Strand remaining 2 GPUs on L40S nodes via heavy CPU consumption (62/64 vCPU used!)
                pl = f"pod-l40s-{local_i:04d}"
                raw_pods[pl] = _make_raw_pod(
                    name=pl,
                    workload_id=f"wl-l40s-pipe-{local_i // 4:03d}",
                    workload_type="inference-batch",
                    priority_class="normal",
                    util_profile="cpu-bottlenecked",
                    cpu_req="62",
                    mem_req="244Gi" if local_i % 2 == 1 else "180Gi",
                    gpu_res_key="nvidia.com/gpu",
                    gpu_req=2,
                    node_name=name,
                    target_gpu_sku="NVIDIA-L40S-48GB",
                )

            elif pool_name == "l4-shared":
                raw_nodes[name] = _make_raw_node(
                    name=name,
                    spine=spine,
                    rack=rack,
                    node_pool=pool_name,
                    network_tier="eth-100g",
                    cpu="32",
                    memory="128Gi",
                    gpu_product="NVIDIA-L4-24GB",
                    gpu_memory="24576",
                    gpu_count=2,
                    gpu_mode="time-sliced",
                    mig_strategy="none",
                    nvlink_domain_size=1,
                    hourly_cost="2.40",
                    ext_resources={"nvidia.com/gpu.shared": "8"},
                    annotations={"kube-sim.io/time-slice-replicas": "4"},
                )
                for s_i in range(2):
                    ps = f"pod-l4-{local_i:04d}-{s_i}"
                    raw_pods[ps] = _make_raw_pod(
                        name=ps,
                        workload_id=f"wl-l4-serve-{local_i // 5:03d}",
                        workload_type="inference-realtime",
                        priority_class="normal",
                        util_profile="bursty-inference" if s_i == 0 else "idle-hoarder",
                        cpu_req="8",
                        mem_req="32Gi",
                        gpu_res_key="nvidia.com/gpu.shared",
                        gpu_req=3,
                        node_name=name,
                        target_gpu_sku="NVIDIA-L4-24GB",
                    )

            else:
                raw_nodes[name] = _make_raw_node(
                    name=name,
                    spine=spine,
                    rack=rack,
                    node_pool=pool_name,
                    network_tier="eth-100g",
                    cpu="128",
                    memory="512Gi",
                    gpu_product="NONE",
                    gpu_memory="0",
                    gpu_count=0,
                    gpu_mode="none",
                    mig_strategy="none",
                    nvlink_domain_size=0,
                    hourly_cost="1.80",
                    ext_resources={},
                )
                pc = f"pod-cpu-{local_i:04d}"
                raw_pods[pc] = _make_raw_pod(
                    name=pc,
                    workload_id=f"wl-cpu-etl-{local_i // 6:03d}",
                    workload_type="cpu-preprocess",
                    priority_class="normal",
                    util_profile="cpu-etl",
                    cpu_req="96",
                    mem_req="384Gi",
                    node_name=name,
                )

    # Seed Pending Gang-Gated workloads (GANG_QUORUM_WAIT)
    for g_idx in range(4):
        wl_id = f"wl-gang-llama405b-{g_idx:02d}"
        gang_id = f"gang-llama405b-{g_idx:02d}"
        for member in range(4):
            p_name = f"{wl_id}-{member}"
            raw_pods[p_name] = _make_raw_pod(
                name=p_name,
                workload_id=wl_id,
                workload_type="pretraining",
                priority_class="critical",
                util_profile="compute-bound",
                cpu_req="128",
                mem_req="1024Gi",
                gpu_res_key="nvidia.com/gpu",
                gpu_req=8,
                target_gpu_sku="NVIDIA-H100-80GB",
                gang_id=gang_id,
                gang_size=4,
                scheduling_gated=True,
            )

    # Seed Unschedulable workloads spanning every FailureCategory
    # 1. FRAGMENTED_GPU (needs 8 H100 GPUs on one node; dozens of scattered 1-2 free H100 GPUs exist)
    raw_pods["wl-unsched-frag-h100-0"] = _make_raw_pod(
        name="wl-unsched-frag-h100-0",
        workload_id="wl-unsched-frag-h100",
        workload_type="pretraining",
        priority_class="high",
        util_profile="compute-bound",
        cpu_req="64",
        mem_req="512Gi",
        gpu_res_key="nvidia.com/gpu",
        gpu_req=8,
        target_gpu_sku="NVIDIA-H100-80GB",
        node_selector={"nvidia.com/gpu.product": "NVIDIA-H100-80GB"},
        unschedulable_msg=f"0/{total_nodes} nodes are available: Insufficient nvidia.com/gpu.",
    )

    # 2. NVLINK_DOMAIN_SPLIT (needs 4 contiguous A100 GPUs; split nodes have 2+2=4 free GPUs)
    raw_pods["wl-unsched-nvlink-a100-0"] = _make_raw_pod(
        name="wl-unsched-nvlink-a100-0",
        workload_id="wl-unsched-nvlink-a100",
        workload_type="finetuning",
        priority_class="high",
        util_profile="compute-bound",
        cpu_req="32",
        mem_req="256Gi",
        gpu_res_key="nvidia.com/gpu",
        gpu_req=4,
        nvlink_contiguous=True,
        target_gpu_sku="NVIDIA-A100-80GB",
        node_selector={
            "nvidia.com/gpu.product": "NVIDIA-A100-80GB",
            "kube-sim.io/free-nvlink4-island": "true",
        },
        unschedulable_msg=f"0/{total_nodes} nodes are available: node(s) didn't match Pod's node affinity/selector.",
    )

    # 3. STRANDED_BY_CPU (needs 2 L40S GPUs + 16 vCPU; L40S nodes have 2 free GPUs, only 2 free vCPU)
    raw_pods["wl-unsched-cpu-strand-0"] = _make_raw_pod(
        name="wl-unsched-cpu-strand-0",
        workload_id="wl-unsched-cpu-strand",
        workload_type="inference-batch",
        priority_class="normal",
        util_profile="cpu-bottlenecked",
        cpu_req="16",
        mem_req="32Gi",
        gpu_res_key="nvidia.com/gpu",
        gpu_req=2,
        target_gpu_sku="NVIDIA-L40S-48GB",
        node_selector={"nvidia.com/gpu.product": "NVIDIA-L40S-48GB"},
        unschedulable_msg=f"0/{total_nodes} nodes are available: Insufficient cpu.",
    )

    # 4. MIG_PROFILE_MISMATCH (requests nvidia.com/mig-3g.40gb, all 3g.40gb slices occupied while 2g/1g free)
    raw_pods["wl-unsched-mig-mismatch-0"] = _make_raw_pod(
        name="wl-unsched-mig-mismatch-0",
        workload_id="wl-unsched-mig-mismatch",
        workload_type="inference-realtime",
        priority_class="high",
        util_profile="bursty-inference",
        cpu_req="8",
        mem_req="32Gi",
        gpu_res_key="nvidia.com/mig-3g.40gb",
        gpu_req=1,
        target_gpu_sku="NVIDIA-A100-80GB",
        unschedulable_msg=f"0/{total_nodes} nodes are available: Insufficient nvidia.com/mig-3g.40gb.",
    )

    # 5. TOPOLOGY_RACK_MISMATCH (multi-pod single-rack job needing more 1-GPU slots in one rack than available)
    for m_i in range(16):
        p_id = f"wl-unsched-rack-topo-{m_i}"
        raw_pods[p_id] = _make_raw_pod(
            name=p_id,
            workload_id="wl-unsched-rack-topo",
            workload_type="finetuning",
            priority_class="normal",
            util_profile="compute-bound",
            cpu_req="16",
            mem_req="64Gi",
            gpu_res_key="nvidia.com/gpu",
            gpu_req=2,
            target_gpu_sku="NVIDIA-A100-80GB",
            require_same_rack=True,
            unschedulable_msg=f"0/{total_nodes} nodes are available: node(s) didn't match pod affinity rules.",
        )

    return raw_nodes, raw_pods
