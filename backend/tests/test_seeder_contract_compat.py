"""Cross-package contract test verifying compatibility with WP-A scenario seeder payloads."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from app.config import REPO_ROOT
from app.state_manager import ClusterStateManager


def test_wpa_seeder_scenario_plan_compatibility() -> None:
    seeder_root = REPO_ROOT / "scripts" / "seeder"
    if not (seeder_root / "kube_sim_seeder" / "scenarios.py").exists():
        pytest.skip("WP-A seeder scenarios.py not present")

    if str(seeder_root) not in sys.path:
        sys.path.insert(0, str(seeder_root))

    from kube_sim_seeder.scenarios import generate_scenario  # type: ignore[import-not-found]

    plan = generate_scenario("default-500")
    raw_nodes: dict[str, dict[str, Any]] = {}
    for n in plan.nodes:
        labels = dict(n.labels)
        if n.name in plan.post_schedule_false_island_nodes:
            labels["kube-sim.io/free-nvlink4-island"] = "false"
        raw_nodes[n.name] = {
            "apiVersion": "v1",
            "kind": "Node",
            "metadata": {
                "name": n.name,
                "labels": labels,
                "annotations": dict(n.annotations),
            },
            "spec": {"taints": list(n.taints)},
            "status": {
                "capacity": dict(n.capacity),
                "allocatable": dict(n.capacity),
                "conditions": [{"type": "Ready", "status": "True"}],
            },
        }

    raw_pods: dict[str, dict[str, Any]] = {}
    for p in plan.baseline_running_pods:
        p_copy = dict(p)
        p_copy["status"] = {
            "phase": "Running",
            "conditions": [{"type": "PodScheduled", "status": "True"}],
        }
        raw_pods[p_copy["metadata"]["name"]] = p_copy

    # Simulate kube-scheduler binding the scheduled_running_pods onto open4_for_scheduler H100 nodes
    open_h100_nodes = [
        n for n in plan.post_schedule_false_island_nodes if "-h100-" in n
    ]
    h100_sched_idx = 0
    for p in plan.scheduled_running_pods:
        p_copy = dict(p)
        p_spec = dict(p_copy["spec"])
        if p_copy["metadata"]["annotations"].get("kube-sim.io/target-gpu-sku") == "NVIDIA-H100-80GB":
            if h100_sched_idx < len(open_h100_nodes):
                p_spec["nodeName"] = open_h100_nodes[h100_sched_idx]
                h100_sched_idx += 1
                p_copy["spec"] = p_spec
                p_copy["status"] = {
                    "phase": "Running",
                    "conditions": [{"type": "PodScheduled", "status": "True"}],
                }
                raw_pods[p_copy["metadata"]["name"]] = p_copy

    for p in plan.pending_gang_pods:
        p_copy = dict(p)
        p_copy["status"] = {
            "phase": "Pending",
            "conditions": [
                {
                    "type": "PodScheduled",
                    "status": "False",
                    "reason": "SchedulingGated",
                    "message": "Scheduling blocked by gate kube-sim.io/gang-quorum",
                }
            ],
        }
        raw_pods[p_copy["metadata"]["name"]] = p_copy

    for p in plan.unschedulable_pods:
        p_copy = dict(p)
        p_copy["status"] = {
            "phase": "Pending",
            "conditions": [
                {
                    "type": "PodScheduled",
                    "status": "False",
                    "reason": "Unschedulable",
                    "message": "0/500 nodes are available: simulated scheduler rejection.",
                }
            ],
        }
        raw_pods[p_copy["metadata"]["name"]] = p_copy

    mgr = ClusterStateManager(enable_background_loops=False)
    snap = mgr.load_raw_cluster_state(raw_nodes, raw_pods, cluster_connected=True)

    assert snap.metrics.nodeCount == 500
    assert snap.metrics.gpuNodeCount == 440
    assert snap.metrics.cpuOnlyNodeCount == 60
    assert snap.metrics.strandedGpus > 0

    categories = set(snap.metrics.unschedulableByCategory.keys())
    expected_categories = {
        "FRAGMENTED_GPU",
        "NVLINK_DOMAIN_SPLIT",
        "STRANDED_BY_CPU",
        "STRANDED_BY_RAM",
        "MIG_PROFILE_MISMATCH",
        "TOPOLOGY_RACK_MISMATCH",
        "INSUFFICIENT_TOTAL_GPU",
    }
    assert expected_categories.issubset(categories), f"Missing categories: {expected_categories - categories}"
