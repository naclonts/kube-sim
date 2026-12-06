"""Unit tests for USENIX ATC '23 FGD fragmentation math, stranding, and X-Ray diagnostics."""

from __future__ import annotations

import pytest

from app.demo_generator import _make_raw_node, _make_raw_pod, generate_synthetic_cluster, make_scenario_node
from app.diagnostics import ClusterDiagnosticIndex
from app.k8s_parser import parse_k8s_node, parse_k8s_pod
from app.metrics import compute_node_fgd_fragmented_gpus
from app.slot_mapper import build_node_snapshot
from app.state_manager import ClusterStateManager


def test_xray_reports_the_actual_blocking_taint_separately_from_topology() -> None:
    tainted = make_scenario_node("gpu-tainted", "h100-whole")
    tainted["spec"]["taints"].extend([
        {"key": "preferred", "effect": "PreferNoSchedule"},
        {"key": "dedicated", "value": "training", "effect": "NoSchedule"},
    ])
    other_spine = make_scenario_node("wrong-spine", "cpu-standard")
    other_spine["metadata"]["labels"]["kube-sim.io/spine"] = "spine-01"
    pod = _make_raw_pod(
        name="pending-pod", workload_id="test-workload", workload_type="cpu-preprocess",
        priority_class="normal", util_profile="cpu-etl", cpu_req="2", mem_req="4Gi",
        node_selector={"kube-sim.io/spine": "spine-00"},
        unschedulable_msg="Unschedulable",
    )
    pod["spec"]["tolerations"] = [
        {"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"},
    ]

    manager = ClusterStateManager(enable_background_loops=False)
    manager.load_raw_cluster_state({"gpu-tainted": tainted, "wrong-spine": other_spine}, {"pending-pod": pod})
    diagnosis = manager.diagnose("test-workload")
    by_node = {evaluation.nodeName: evaluation for evaluation in diagnosis.nodeEvaluations}
    assert by_node["gpu-tainted"].code == "UNTOLERATED_TAINT"
    assert by_node["gpu-tainted"].detail == "Untolerated node taint (dedicated=training:NoSchedule)"
    assert by_node["wrong-spine"].code == "TOPOLOGY_MISMATCH"
    assert diagnosis.failureCategory == "UNTOLERATED_TAINT"


def test_fgd_fragmentation_empty_vs_scattered_vs_nvlink_split_vs_stranded() -> None:
    # 1. Empty 8-GPU H100 & empty 4-GPU L40S -> 0.0 fragmented GPUs
    raw_h100 = _make_raw_node(
        name="h100-empty",
        spine="spine-00",
        rack="rack-s00-r00",
        node_pool="h100-whole",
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
    raw_l40s = _make_raw_node(
        name="l40s-empty",
        spine="spine-00",
        rack="rack-s00-r00",
        node_pool="l40s-whole",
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
    p_h100 = parse_k8s_node(raw_h100)
    p_l40s = parse_k8s_node(raw_l40s)
    s_h100, _ = build_node_snapshot(p_h100, [])
    s_l40s, _ = build_node_snapshot(p_l40s, [])
    idx = ClusterDiagnosticIndex([s_h100, s_l40s], {"h100-empty": p_h100, "l40s-empty": p_l40s})

    assert compute_node_fgd_fragmented_gpus(s_h100, idx.entries[0]) == 0.0
    assert compute_node_fgd_fragmented_gpus(s_l40s, idx.entries[1]) == 0.0

    # 2. Scattered 1 free GPU on H100 (7/8 allocated) -> 0.85 fragmented GPUs
    pod_7g = parse_k8s_pod(
        _make_raw_pod(
            name="pod-7g",
            workload_id="wl-7g",
            workload_type="pretraining",
            priority_class="high",
            util_profile="compute-bound",
            cpu_req="96",
            mem_req="512Gi",
            gpu_res_key="nvidia.com/gpu",
            gpu_req=7,
            node_name="h100-empty",
        )
    )
    assert pod_7g is not None
    s_h100_1free, _ = build_node_snapshot(p_h100, [pod_7g])
    idx_1free = ClusterDiagnosticIndex([s_h100_1free], {"h100-empty": p_h100})
    assert compute_node_fgd_fragmented_gpus(s_h100_1free, idx_1free.entries[0]) == pytest.approx(0.85)

    # 3. Dual-island A100: intact 4-GPU island (0,1,2,3 occupied) vs split 2+2 (0,1,4,5 occupied)
    raw_a100 = _make_raw_node(
        name="a100-dual",
        spine="spine-00",
        rack="rack-s00-r00",
        node_pool="a100-whole",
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
    )
    p_a100 = parse_k8s_node(raw_a100)
    pod_intact = parse_k8s_pod(
        _make_raw_pod(
            name="pod-intact",
            workload_id="wl-intact",
            workload_type="finetuning",
            priority_class="high",
            util_profile="compute-bound",
            cpu_req="48",
            mem_req="256Gi",
            gpu_res_key="nvidia.com/gpu",
            gpu_req=4,
            gpu_indices="0,1,2,3",
            node_name="a100-dual",
        )
    )
    pod_split = parse_k8s_pod(
        _make_raw_pod(
            name="pod-split",
            workload_id="wl-split",
            workload_type="finetuning",
            priority_class="high",
            util_profile="compute-bound",
            cpu_req="48",
            mem_req="256Gi",
            gpu_res_key="nvidia.com/gpu",
            gpu_req=4,
            gpu_indices="0,1,4,5",
            node_name="a100-dual",
        )
    )
    assert pod_intact is not None and pod_split is not None
    s_intact, _ = build_node_snapshot(p_a100, [pod_intact])
    s_split, _ = build_node_snapshot(p_a100, [pod_split])
    idx_pair = ClusterDiagnosticIndex([s_intact, s_split], {"a100-dual": p_a100})

    frag_intact = compute_node_fgd_fragmented_gpus(s_intact, idx_pair.entries[0])
    frag_split = compute_node_fgd_fragmented_gpus(s_split, idx_pair.entries[1])
    assert frag_split > frag_intact
    assert frag_intact == pytest.approx(1.20)
    assert frag_split == pytest.approx(2.60)

    # 4. CPU-stranded node (<4 free vCPU): 100% of free GPUs fragmented
    pod_cpu_hog = parse_k8s_pod(
        _make_raw_pod(
            name="pod-cpu-hog",
            workload_id="wl-hog",
            workload_type="inference-batch",
            priority_class="normal",
            util_profile="cpu-bottlenecked",
            cpu_req="62",
            mem_req="128Gi",
            gpu_res_key="nvidia.com/gpu",
            gpu_req=1,
            node_name="l40s-empty",
        )
    )
    assert pod_cpu_hog is not None
    s_stranded, _ = build_node_snapshot(p_l40s, [pod_cpu_hog])
    assert s_stranded.isStrandedByCpuOrRam is True
    idx_str = ClusterDiagnosticIndex([s_stranded], {"l40s-empty": p_l40s})
    assert compute_node_fgd_fragmented_gpus(s_stranded, idx_str.entries[0]) == pytest.approx(3.0)


def test_all_failure_categories_and_xray_node_codes() -> None:
    nodes, pods = generate_synthetic_cluster("default-500", override_node_count=60)

    # Also inject explicit RAM-stranded & Insufficient-Total-GPU & Scheduler-Queue workloads
    pods["wl-unsched-ram-strand-0"] = _make_raw_pod(
        name="wl-unsched-ram-strand-0",
        workload_id="wl-unsched-ram-strand",
        workload_type="inference-batch",
        priority_class="normal",
        util_profile="vram-heavy",
        cpu_req="1",
        mem_req="200Gi",
        gpu_res_key="nvidia.com/gpu",
        gpu_req=2,
        target_gpu_sku="NVIDIA-L40S-48GB",
        unschedulable_msg="0/60 nodes are available: Insufficient memory.",
    )
    pods["wl-unsched-insuff-0"] = _make_raw_pod(
        name="wl-unsched-insuff-0",
        workload_id="wl-unsched-insuff",
        workload_type="pretraining",
        priority_class="normal",
        util_profile="compute-bound",
        cpu_req="16",
        mem_req="64Gi",
        gpu_res_key="nvidia.com/gpu",
        gpu_req=8,
        target_gpu_sku="NVIDIA-H100-80GB",
        gang_id="gang-huge",
        gang_size=50,
        unschedulable_msg="0/60 nodes are available: Insufficient nvidia.com/gpu.",
    )
    # Create 50 unschedulable pods for wl-unsched-insuff so total needed > global free
    for i in range(1, 50):
        pods[f"wl-unsched-insuff-{i}"] = _make_raw_pod(
            name=f"wl-unsched-insuff-{i}",
            workload_id="wl-unsched-insuff",
            workload_type="pretraining",
            priority_class="normal",
            util_profile="compute-bound",
            cpu_req="16",
            mem_req="64Gi",
            gpu_res_key="nvidia.com/gpu",
            gpu_req=8,
            target_gpu_sku="NVIDIA-H100-80GB",
            unschedulable_msg="0/60 nodes are available: Insufficient nvidia.com/gpu.",
        )

    pods["wl-sched-queue-0"] = _make_raw_pod(
        name="wl-sched-queue-0",
        workload_id="wl-sched-queue",
        workload_type="finetuning",
        priority_class="normal",
        util_profile="compute-bound",
        cpu_req="4",
        mem_req="16Gi",
        gpu_res_key="nvidia.com/gpu",
        gpu_req=1,
    )

    mgr = ClusterStateManager(enable_background_loops=False)
    gang_workload = "wl-gang-llama405b-00"
    snap = mgr.load_raw_cluster_state(nodes, pods, cluster_connected=True, scheduling_resources={
        "podgroups": [{
            "metadata": {"name": "gang-llama405b-00",
                         "labels": {"kube-sim.io/workload-id": gang_workload}},
            "spec": {"schedulingPolicy": {"gang": {"minCount": 4}}},
            "status": {"conditions": [{"type": "PodGroupScheduled", "status": "False",
                                        "reason": "Unschedulable"}]},
        }],
    })

    wl_by_id = {w.workloadId: w for w in snap.workloads}
    assert wl_by_id["wl-unsched-frag-h100"].failureCategory == "FRAGMENTED_GPU"
    assert wl_by_id["wl-unsched-nvlink-a100"].failureCategory == "NVLINK_DOMAIN_SPLIT"
    assert wl_by_id["wl-unsched-cpu-strand"].failureCategory == "STRANDED_BY_CPU"
    assert wl_by_id["wl-unsched-ram-strand"].failureCategory == "STRANDED_BY_RAM"
    assert wl_by_id["wl-unsched-mig-mismatch"].failureCategory == "MIG_PROFILE_MISMATCH"
    assert wl_by_id["wl-unsched-rack-topo"].failureCategory == "TOPOLOGY_RACK_MISMATCH"
    assert wl_by_id["wl-unsched-insuff"].failureCategory == "INSUFFICIENT_TOTAL_GPU"
    assert wl_by_id["wl-gang-llama405b-00"].failureCategory == "GANG_QUORUM_WAIT"
    assert wl_by_id["wl-sched-queue"].failureCategory == "SCHEDULER_QUEUE"

    # Verify X-Ray diagnosis covers all 60 nodes and sums fit + rejected accurately
    diag_nvlink = mgr.diagnose("wl-unsched-nvlink-a100")
    assert len(diag_nvlink.nodeEvaluations) == 60
    assert diag_nvlink.fitNodeCount == 0
    assert diag_nvlink.rejectedByCode.get("NVLINK_DOMAIN_SPLIT", 0) > 0
    assert diag_nvlink.rejectedByCode.get("WRONG_GPU_SKU", 0) > 0
    assert diag_nvlink.rejectedByCode.get("CPU_ONLY_NODE", 0) > 0
    assert sum(diag_nvlink.rejectedByCode.values()) + diag_nvlink.fitNodeCount == 60
