from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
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

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_KUBECONFIG = str(REPO_ROOT / ".kwok" / "clusters" / "kube-sim" / "kubeconfig.yaml")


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


async def run_seed(preset_id: str, kubeconfig_path: str, concurrency: int) -> None:
    t0 = time.perf_counter()
    print(f"[seeder] Generating blueprint for preset '{preset_id}'...")
    plan = generate_scenario(preset_id)

    async with AsyncK8sClient(kubeconfig_path=kubeconfig_path, concurrency=concurrency) as client:
        t_clean = time.perf_counter()
        await client.ensure_namespace(WORKLOAD_NAMESPACE, preset_id)
        await client.wipe_workload_pods(WORKLOAD_NAMESPACE)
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
        await asyncio.gather(
            *[
                client.request(
                    "POST",
                    f"/api/v1/namespaces/{WORKLOAD_NAMESPACE}/pods",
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
        await asyncio.gather(
            *[
                client.request(
                    "POST",
                    f"/api/v1/namespaces/{WORKLOAD_NAMESPACE}/pods",
                    body=pod,
                )
                for pod in plan.scheduled_running_pods
            ]
        )

        sched_names = {p["metadata"]["name"] for p in plan.scheduled_running_pods}
        for _ in range(60):
            resp = await client.request("GET", f"/api/v1/namespaces/{WORKLOAD_NAMESPACE}/pods")
            bound = sum(
                1
                for item in resp.get("items", [])
                if item["metadata"]["name"] in sched_names and item.get("spec", {}).get("nodeName")
            )
            if bound == len(sched_names):
                break
            await asyncio.sleep(0.15)
        else:
            raise RuntimeError(
                f"Expected kube-scheduler to bind all {len(sched_names)} incoming Running pods, "
                f"only {bound} bound"
            )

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
            f"[seeder] kube-scheduler bound {len(sched_names)} live incoming workloads "
            f"in {time.perf_counter() - t_sched:.2f}s"
        )

        # 4. Submit Gang-Gated Pending + Live kube-scheduler Unschedulable Workloads
        t_queue = time.perf_counter()
        queue_pods = plan.pending_gang_pods + plan.unschedulable_pods
        await asyncio.gather(
            *[
                client.request(
                    "POST",
                    f"/api/v1/namespaces/{WORKLOAD_NAMESPACE}/pods",
                    body=pod,
                )
                for pod in queue_pods
            ]
        )

        expected_running = len(plan.baseline_running_pods) + len(plan.scheduled_running_pods)
        expected_gated = len(plan.pending_gang_pods)
        expected_unsched = len(plan.unschedulable_pods)

        running_cnt = 0
        gated_cnt = 0
        unsched_cnt = 0
        for _ in range(80):
            resp = await client.request("GET", f"/api/v1/namespaces/{WORKLOAD_NAMESPACE}/pods")
            running_cnt = 0
            gated_cnt = 0
            unsched_cnt = 0
            for item in resp.get("items", []):
                phase = item.get("status", {}).get("phase", "")
                if phase == "Running":
                    running_cnt += 1
                    continue
                conds = item.get("status", {}).get("conditions") or []
                gates = item.get("spec", {}).get("schedulingGates") or []
                if gates or any(c.get("reason") == "SchedulingGated" for c in conds):
                    gated_cnt += 1
                elif any(
                    c.get("type") == "PodScheduled"
                    and c.get("status") == "False"
                    and c.get("reason") == "Unschedulable"
                    for c in conds
                ):
                    unsched_cnt += 1

            if (
                running_cnt == expected_running
                and gated_cnt == expected_gated
                and unsched_cnt == expected_unsched
            ):
                break
            await asyncio.sleep(0.2)

        print(
            f"[seeder] Reconciled pod states in {time.perf_counter() - t_queue:.2f}s: "
            f"Running={running_cnt}/{expected_running}, "
            f"SchedulingGated={gated_cnt}/{expected_gated}, "
            f"Unschedulable={unsched_cnt}/{expected_unsched}"
        )

        # Record final seed metadata on namespace
        await client.request(
            "PATCH",
            f"/api/v1/namespaces/{WORKLOAD_NAMESPACE}",
            body={
                "metadata": {
                    "annotations": {
                        "kube-sim.io/active-preset": preset_id,
                        "kube-sim.io/seeded-at": datetime.now(timezone.utc).isoformat(),
                    }
                }
            },
            content_type="application/merge-patch+json",
        )

    total_elapsed = time.perf_counter() - t0
    print(
        f"[seeder] DONE preset='{preset_id}' nodes={len(plan.nodes)} "
        f"pods={running_cnt + gated_cnt + unsched_cnt} elapsed={total_elapsed:.2f}s"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed kube-sim KWOK cluster scenarios")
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
    asyncio.run(run_seed(args.preset, args.kubeconfig, args.concurrency))
    return 0


if __name__ == "__main__":
    sys.exit(main())
