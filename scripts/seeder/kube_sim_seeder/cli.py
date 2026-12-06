from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kube_sim_seeder.k8s_client import AsyncK8sClient
from kube_sim_seeder.scenarios import (
    VALID_PRESETS,
    WORKLOAD_NAMESPACE,
    NodeSpecPlan,
    generate_scenario,
)
from kube_sim_seeder.strategies import STRATEGIES
from kube_sim_seeder.strategies.common import COMPARISON_WORKLOAD, SCHEDULERS, WORKLOAD_ID, configure_pod
from kube_sim_seeder.strategies.k8s_native import NATIVE_API
from kube_sim_seeder.strategies.kueue import JOBSET_API, KUEUE_API

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_KUBECONFIG = str(REPO_ROOT / ".kwok" / "clusters" / "kube-sim" / "kubeconfig.yaml")
PODS_PATH = f"/api/v1/namespaces/{WORKLOAD_NAMESPACE}/pods"
MANAGED_SELECTOR = "kube-sim.io%2Fmanaged%3Dtrue"


def _build_node_status_patch(node: NodeSpecPlan, idx: int, now_iso: str) -> dict[str, Any]:
    ip = f"10.240.{(idx // 250) % 256}.{(idx % 250) + 1}"
    return {
        "status": {
            "capacity": dict(node.capacity),
            "allocatable": dict(node.capacity),
            "phase": "Running",
            "conditions": [
                {
                    "type": "Ready",
                    "status": "True",
                    "lastHeartbeatTime": now_iso,
                    "lastTransitionTime": now_iso,
                    "reason": "KubeletReady",
                    "message": "kwok kubelet is posting ready status",
                }
            ],
            "addresses": [
                {"type": "InternalIP", "address": ip},
                {"type": "Hostname", "address": node.name},
            ],
            "daemonEndpoints": {"kubeletEndpoint": {"Port": 10250}},
            "nodeInfo": {
                "architecture": "amd64",
                "operatingSystem": "linux",
                "kubeletVersion": "kwok-v0.8.0",
                "containerRuntimeVersion": "kwok-v0.8.0",
                "kernelVersion": "6.8.0-kwok",
                "kubeProxyVersion": "kwok-v0.8.0",
            },
        }
    }


async def _create_and_patch_node(
    client: AsyncK8sClient, node: NodeSpecPlan, idx: int, now_iso: str
) -> None:
    spec: dict[str, Any] = {}
    if node.taints:
        spec["taints"] = node.taints

    body = {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {
            "name": node.name,
            "labels": node.labels,
            "annotations": node.annotations,
        },
        "spec": spec,
    }
    await client.request("POST", "/api/v1/nodes", body=body)
    await client.request(
        "PATCH",
        f"/api/v1/nodes/{node.name}/status",
        body=_build_node_status_patch(node, idx, now_iso),
        content_type="application/merge-patch+json",
    )


async def _verify_and_repair_node_statuses(
    client: AsyncK8sClient, nodes: list[NodeSpecPlan], now_iso: str
) -> None:
    expected_by_name = {n.name: (idx, n) for idx, n in enumerate(nodes)}
    # Brief pause so any queued kwok-controller node-initialize events flush first
    await asyncio.sleep(0.3)

    for attempt in range(8):
        resp = await client.request("GET", "/api/v1/nodes")
        live_by_name = {item["metadata"]["name"]: item for item in resp.get("items", [])}

        to_repair: list[tuple[int, NodeSpecPlan]] = []
        for name, (idx, node) in expected_by_name.items():
            live = live_by_name.get(name)
            if live is None:
                continue
            status = live.get("status", {})
            alloc = status.get("allocatable") or {}
            conds = status.get("conditions") or []
            is_ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in conds)
            if not is_ready or alloc != node.capacity:
                to_repair.append((idx, node))

        if not to_repair:
            return

        await asyncio.gather(
            *[
                client.request(
                    "PATCH",
                    f"/api/v1/nodes/{node.name}/status",
                    body={
                        "status": {
                            # Null first via merge-patch to drop any extra keys like '1M' pods if raced
                            "capacity": None,
                            "allocatable": None,
                        }
                    },
                    content_type="application/merge-patch+json",
                )
                for _, node in to_repair
            ]
        )
        await asyncio.gather(
            *[
                client.request(
                    "PATCH",
                    f"/api/v1/nodes/{node.name}/status",
                    body=_build_node_status_patch(node, idx, now_iso),
                    content_type="application/merge-patch+json",
                )
                for idx, node in to_repair
            ]
        )
        await asyncio.sleep(0.25)


async def _clean_workloads(client: AsyncK8sClient) -> None:
    namespace = WORKLOAD_NAMESPACE
    await client.delete_collection(
        f"/apis/{JOBSET_API}/namespaces/{namespace}/jobsets", selector=MANAGED_SELECTOR
    )
    await asyncio.gather(*(
        client.delete_collection(path, selector=MANAGED_SELECTOR)
        for path in (
            f"/apis/batch/v1/namespaces/{namespace}/jobs",
            f"/apis/apps/v1/namespaces/{namespace}/deployments",
        )
    ))
    await client.wipe_workload_pods(namespace)
    await asyncio.gather(
        client.delete_collection(f"/apis/{KUEUE_API}/namespaces/{namespace}/workloads"),
        client.delete_collection(f"/apis/{NATIVE_API}/namespaces/{namespace}/workloads",
                                 selector=MANAGED_SELECTOR),
        client.delete_collection(f"/apis/{NATIVE_API}/namespaces/{namespace}/podgroups",
                                 selector=MANAGED_SELECTOR),
    )
    for path in (
        f"/apis/{KUEUE_API}/namespaces/{namespace}/localqueues",
        f"/apis/{KUEUE_API}/clusterqueues",
        f"/apis/{KUEUE_API}/resourceflavors",
        f"/apis/{KUEUE_API}/topologies",
    ):
        await client.delete_collection(path, selector=MANAGED_SELECTOR)


async def _wait_for_bound_pods(
    client: AsyncK8sClient, expected: Counter[str], *, required: bool = True,
) -> list[dict[str, Any]]:
    for _ in range(100 if required else 20):
        response = await client.request("GET", PODS_PATH)
        pods = response.get("items", [])
        bound = Counter(
            pod["metadata"].get("labels", {}).get(WORKLOAD_ID)
            for pod in pods if pod.get("spec", {}).get("nodeName")
            and not pod["metadata"].get("deletionTimestamp")
        )
        if all(bound[workload_id] >= count for workload_id, count in expected.items()):
            return pods
        await asyncio.sleep(0.25)
    if required:
        missing = dict(expected - bound)
        raise RuntimeError(f"kube-scheduler did not bind the expected incoming pods: {missing}")
    return pods


async def run_seed(
    preset_id: str, kubeconfig_path: str, concurrency: int,
    strategy_id: str = "kueue", scoring: str = "spread",
) -> None:
    t0 = time.perf_counter()
    print(f"[seeder] Generating blueprint for preset '{preset_id}'...")
    plan = generate_scenario(preset_id)
    strategy = STRATEGIES[strategy_id]

    async with AsyncK8sClient(kubeconfig_path=kubeconfig_path, concurrency=concurrency) as client:
        t_clean = time.perf_counter()
        await client.ensure_namespace(WORKLOAD_NAMESPACE)
        await _clean_workloads(client)
        await client.wipe_fake_nodes()
        print(f"[seeder] Cleaned existing cluster state in {time.perf_counter() - t_clean:.2f}s")

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        # 1. Create Nodes + patch /status capacities & Ready=True
        t_nodes = time.perf_counter()
        await asyncio.gather(
            *[
                _create_and_patch_node(client, node, idx, now_iso)
                for idx, node in enumerate(plan.nodes)
            ]
        )
        await _verify_and_repair_node_statuses(client, plan.nodes, now_iso)
        print(
            f"[seeder] Seeded & verified {len(plan.nodes)} Ready nodes with GPU/MIG capacities "
            f"in {time.perf_counter() - t_nodes:.2f}s"
        )

        # 2. Seed Baseline Sculpted Running Pods
        t_base = time.perf_counter()
        for pod in plan.baseline_running_pods:
            configure_pod(pod, strategy_id, scoring)
        await asyncio.gather(
            *[
                client.request(
                    "POST",
                    PODS_PATH,
                    body=pod,
                )
                for pod in plan.baseline_running_pods
            ]
        )
        print(
            f"[seeder] Created {len(plan.baseline_running_pods)} baseline Running pods "
            f"in {time.perf_counter() - t_base:.2f}s"
        )

        # Give kube-scheduler informer cache a moment to ingest all baseline bound pods
        await asyncio.sleep(0.4)

        # 3. Submit Incoming Running Workloads (scheduled live by kube-scheduler!)
        t_sched = time.perf_counter()
        await strategy.submit_workloads(
            client, WORKLOAD_NAMESPACE, plan.scheduled_running_pods, scoring, incoming=True
        )
        bound_pods = await _wait_for_bound_pods(client, Counter(
            pod["metadata"]["labels"][WORKLOAD_ID] for pod in plan.scheduled_running_pods
        ))

        # Mark filled island nodes as no longer having a free 4-GPU island
        if plan.post_schedule_false_island_nodes:
            await asyncio.gather(
                *[
                    client.request(
                        "PATCH",
                        f"/api/v1/nodes/{nname}",
                        body={
                            "metadata": {
                                "labels": {"kube-sim.io/free-nvlink4-island": "false"}
                            }
                        },
                        content_type="application/merge-patch+json",
                    )
                    for nname in plan.post_schedule_false_island_nodes
                ]
            )
        print(
            f"[seeder] kube-scheduler bound {len(plan.scheduled_running_pods)} incoming pods "
            f"in {time.perf_counter() - t_sched:.2f}s"
        )

        # 4. Submit the remaining workloads through the selected admission policy.
        t_queue = time.perf_counter()
        await strategy.setup_cluster_objects(client, plan, WORKLOAD_NAMESPACE, bound_pods)
        queue_pods = plan.pending_gang_pods + plan.unschedulable_pods
        if strategy_id == "raw" and preset_id == "fragmented-hotspot":
            # Let the comparison gang claim the two open nodes before its competitors.
            comparison = [
                pod for pod in queue_pods if pod["metadata"]["labels"][WORKLOAD_ID] == COMPARISON_WORKLOAD
            ]
            await strategy.submit_workloads(client, WORKLOAD_NAMESPACE, comparison, scoring)
            await _wait_for_bound_pods(client, Counter({COMPARISON_WORKLOAD: 2}), required=False)
            queue_pods = [
                pod for pod in queue_pods if pod["metadata"]["labels"][WORKLOAD_ID] != COMPARISON_WORKLOAD
            ]
        await strategy.submit_workloads(client, WORKLOAD_NAMESPACE, queue_pods, scoring)
        print(
            f"[seeder] Submitted {strategy_id} workloads in {time.perf_counter() - t_queue:.2f}s"
        )

        # Record final seed metadata on namespace
        await client.request(
            "PATCH",
            f"/api/v1/namespaces/{WORKLOAD_NAMESPACE}",
            body={
                "metadata": {
                    "annotations": {
                        "kube-sim.io/active-preset": preset_id,
                        "kube-sim.io/active-strategy": strategy_id,
                        "kube-sim.io/scoring-profile": scoring,
                        "kube-sim.io/seeded-at": datetime.now(timezone.utc).isoformat(),
                    }
                }
            },
            content_type="application/merge-patch+json",
        )

    total_elapsed = time.perf_counter() - t0
    print(
        f"[seeder] DONE preset='{preset_id}' strategy={strategy_id} scoring={scoring} "
        f"nodes={len(plan.nodes)} elapsed={total_elapsed:.2f}s"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed kube-sim KWOK cluster scenarios")
    parser.add_argument(
        "--strategy", choices=STRATEGIES, default="kueue", help="Workload admission strategy",
    )
    parser.add_argument(
        "--scoring", choices=SCHEDULERS, default="spread", help="Scheduler node scoring profile",
    )
    parser.add_argument(
        "--preset",
        required=True,
        choices=VALID_PRESETS,
        help="Scenario preset identifier",
    )
    parser.add_argument(
        "--kubeconfig",
        default=os.environ.get("KUBECONFIG", DEFAULT_KUBECONFIG),
        help="Path to kubeconfig file",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=96,
        help="Max concurrent K8s REST requests",
    )
    args = parser.parse_args(argv)
    asyncio.run(run_seed(args.preset, args.kubeconfig, args.concurrency, args.strategy, args.scoring))
    return 0


if __name__ == "__main__":
    sys.exit(main())
