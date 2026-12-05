"""Unit tests for Kubernetes quantity parsing and deterministic GPU/MIG/shared slot mapping."""

from __future__ import annotations

import json

import pytest

from app.demo_generator import _make_raw_node, _make_raw_pod
from app.k8s_parser import (
    parse_cpu_cores,
    parse_k8s_node,
    parse_k8s_pod,
    parse_memory_mib,
    parse_mig_profile_spec,
)
from app.slot_mapper import build_node_snapshot


def test_k8s_quantity_parsing() -> None:
    assert parse_cpu_cores("192") == pytest.approx(192.0)
    assert parse_cpu_cores("500m") == pytest.approx(0.5)
    assert parse_cpu_cores("250000000n") == pytest.approx(0.25)
    assert parse_cpu_cores(64) == pytest.approx(64.0)

    assert parse_memory_mib("1536Gi") == pytest.approx(1536.0 * 1024.0)
    assert parse_memory_mib("81920Mi") == pytest.approx(81920.0)
    assert parse_memory_mib("2048Ki") == pytest.approx(2.0)
    assert parse_memory_mib(1024 * 1024 * 128) == pytest.approx(128.0)


def test_mig_profile_specs_match_architecture_contract() -> None:
    assert parse_mig_profile_spec("1g.10gb") == (0.1429, 10240)
    assert parse_mig_profile_spec("2g.20gb") == (0.2857, 20480)
    assert parse_mig_profile_spec("3g.40gb") == (0.4286, 40960)
    assert parse_mig_profile_spec("7g.80gb") == (1.0, 81920)


def test_dual_island_a100_explicit_gpu_indices_mapping() -> None:
    raw_node = _make_raw_node(
        name="node-a100-01",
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
    raw_pod = _make_raw_pod(
        name="pod-split-0",
        workload_id="wl-split",
        workload_type="finetuning",
        priority_class="high",
        util_profile="compute-bound",
        cpu_req="64",
        mem_req="512Gi",
        gpu_res_key="nvidia.com/gpu",
        gpu_req=4,
        gpu_indices="0,1,4,5",
        node_name="node-a100-01",
    )

    pnode = parse_k8s_node(raw_node)
    ppod = parse_k8s_pod(raw_pod)
    assert ppod is not None

    snap, _ = build_node_snapshot(pnode, [ppod])
    assert len(snap.gpuLines) == 8
    assert [l.nvlinkDomainId for l in snap.gpuLines] == [0, 0, 0, 0, 1, 1, 1, 1]
    allocated_indices = [l.physicalGpuIndex for l in snap.gpuLines if l.allocated]
    assert allocated_indices == [0, 1, 4, 5]
    assert snap.freeWholeGpus == 4
    assert snap.allocatedGpuEquivalents == 4.0
    assert snap.freeGpuEquivalents == 4.0


def test_mig_and_time_sliced_slot_mapping() -> None:
    mig_layout = json.dumps(
        [
            {"gpu": 0, "slices": ["3g.40gb", "3g.40gb"]},
            {"gpu": 1, "slices": ["1g.10gb"] * 7},
        ]
    )
    raw_mig_node = _make_raw_node(
        name="node-mig-01",
        spine="spine-00",
        rack="rack-s00-r00",
        node_pool="a100-mig",
        network_tier="roce-400g",
        cpu="128",
        memory="1024Gi",
        gpu_product="NVIDIA-A100-80GB",
        gpu_memory="81920",
        gpu_count=2,
        gpu_mode="mig",
        mig_strategy="mixed",
        nvlink_domain_size=1,
        hourly_cost="19.20",
        ext_resources={"nvidia.com/mig-3g.40gb": "2", "nvidia.com/mig-1g.10gb": "7"},
        annotations={"kube-sim.io/mig-layout": mig_layout},
    )
    pod_3g = parse_k8s_pod(
        _make_raw_pod(
            name="pod-3g",
            workload_id="wl-3g",
            workload_type="inference-realtime",
            priority_class="high",
            util_profile="bursty-inference",
            cpu_req="16",
            mem_req="64Gi",
            gpu_res_key="nvidia.com/mig-3g.40gb",
            gpu_req=1,
            node_name="node-mig-01",
        )
    )
    pod_1g = parse_k8s_pod(
        _make_raw_pod(
            name="pod-1g",
            workload_id="wl-1g",
            workload_type="notebook-interactive",
            priority_class="normal",
            util_profile="idle-hoarder",
            cpu_req="8",
            mem_req="32Gi",
            gpu_res_key="nvidia.com/mig-1g.10gb",
            gpu_req=2,
            node_name="node-mig-01",
        )
    )
    assert pod_3g is not None and pod_1g is not None
    mig_snap, _ = build_node_snapshot(parse_k8s_node(raw_mig_node), [pod_3g, pod_1g])
    assert len(mig_snap.gpuLines) == 9
    assert mig_snap.gpuLines[0].lineId == "gpu-0/mig-0"
    assert mig_snap.gpuLines[0].allocated is True
    assert mig_snap.gpuLines[0].podName == "pod-3g"
    assert mig_snap.gpuLines[0].vramAllocatedMiB == 40960
    assert mig_snap.gpuLines[1].allocated is False
    assert mig_snap.gpuLines[2].allocated is True
    assert mig_snap.gpuLines[2].podName == "pod-1g"
    assert mig_snap.gpuLines[3].allocated is True

    # Time-sliced L4 node
    raw_l4 = _make_raw_node(
        name="node-l4-01",
        spine="spine-00",
        rack="rack-s00-r01",
        node_pool="l4-shared",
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
    pod_shared = parse_k8s_pod(
        _make_raw_pod(
            name="pod-shared",
            workload_id="wl-shared",
            workload_type="inference-realtime",
            priority_class="normal",
            util_profile="bursty-inference",
            cpu_req="8",
            mem_req="32Gi",
            gpu_res_key="nvidia.com/gpu.shared",
            gpu_req=3,
            node_name="node-l4-01",
        )
    )
    assert pod_shared is not None
    l4_snap, _ = build_node_snapshot(parse_k8s_node(raw_l4), [pod_shared])
    assert len(l4_snap.gpuLines) == 8
    assert l4_snap.gpuLines[0].profile == "shared-1/4"
    assert l4_snap.gpuLines[0].vramCapacityMiB == 6144
    assert l4_snap.allocatedGpuEquivalents == pytest.approx(0.75)
    assert l4_snap.freeGpuEquivalents == pytest.approx(1.25)
