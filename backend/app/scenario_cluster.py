"""Apply scenario changes to the simulator-owned resources in the live KWOK cluster."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException

from app.config import WORKLOAD_NAMESPACE
from app.k8s_client import AsyncK8sClient
from app.k8s_parser import parse_cpu_cores, parse_memory_mib
from app.scenario_files import is_simulator_node, is_simulator_pod
from app.scheduling import QUEUE_LABEL, RESOURCES, object_labels, object_meta, resource_store

NODE_PATH = "/api/v1/nodes"
NAMESPACE_PATH = f"/api/v1/namespaces/{WORKLOAD_NAMESPACE}"
POD_PATH = f"{NAMESPACE_PATH}/pods"
_CONCURRENCY = 32


async def _for_resources(
    resources: list[dict[str, Any]],
    operation: Callable[[dict[str, Any]], Awaitable[Any]],
) -> None:
    for offset in range(0, len(resources), _CONCURRENCY):
        results = await asyncio.gather(
            *(operation(resource) for resource in resources[offset : offset + _CONCURRENCY]),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result


async def mark_scenario(client: AsyncK8sClient, preset: str | None) -> None:
    namespace = await client.request("GET", NAMESPACE_PATH, allow_not_found=True)
    if namespace is None:
        await client.request(
            "POST", "/api/v1/namespaces",
            body={"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": WORKLOAD_NAMESPACE}},
        )
    await client.request(
        "PATCH", NAMESPACE_PATH,
        body={"metadata": {"annotations": {
            "kube-sim.io/active-preset": preset,
            "kube-sim.io/seeded-at": datetime.now(timezone.utc).isoformat(),
        }}},
        merge_patch=True,
    )


async def create_node(
    client: AsyncK8sClient, node: dict[str, Any], *, dry_run: bool = False
) -> None:
    manifest = {key: value for key, value in node.items() if key != "status"}
    if dry_run:
        manifest["metadata"] = {**manifest["metadata"], "generateName": "kube-sim-check-"}
        del manifest["metadata"]["name"]
        await client.request("POST", NODE_PATH, body=manifest, params={"dryRun": "All"})
        return

    created = await client.request("POST", NODE_PATH, body=manifest)
    name = manifest["metadata"]["name"]
    path = f"{NODE_PATH}/{name}"
    status = dict(node["status"])
    now = datetime.now(timezone.utc).isoformat()
    status.update({
        "phase": "Running",
        "conditions": [
            {**condition, "lastHeartbeatTime": now, "lastTransitionTime": now}
            for condition in status["conditions"]
        ],
    })
    try:
        # KWOK's initialization stage writes default capacity when a node first
        # appears. Wait for that write before installing this node's hardware.
        for _ in range(60):
            live = await client.request("GET", path)
            initial_status = (live or {}).get("status") or {}
            if (initial_status.get("nodeInfo") or {}).get("kubeletVersion"):
                break
            await asyncio.sleep(0.1)
        else:
            raise HTTPException(status_code=503, detail=f"KWOK did not initialize node {name}")

        for field in ("capacity", "allocatable"):
            if field in status:
                status[field] = {
                    **dict.fromkeys(initial_status.get(field) or {}),
                    **status[field],
                }
        await client.request(
            "PATCH", f"{path}/status", body={"status": status}, merge_patch=True
        )
    except Exception:
        if created is not None:
            await delete_resource(client, NODE_PATH, created)
        raise


async def create_pod(
    client: AsyncK8sClient, pod: dict[str, Any], *, dry_run: bool = False
) -> None:
    manifest = {key: value for key, value in pod.items() if key != "status"}
    manifest["metadata"] = {
        key: value for key, value in manifest["metadata"].items() if key != "creationTimestamp"
    }
    params = None
    if dry_run:
        manifest["metadata"]["generateName"] = "kube-sim-check-"
        del manifest["metadata"]["name"]
        params = {"dryRun": "All"}
    await client.request("POST", POD_PATH, body=manifest, params=params)


async def delete_resource(
    client: AsyncK8sClient, collection_path: str, resource: dict[str, Any],
    *, propagation_policy: str | None = None,
) -> None:
    meta = resource["metadata"]
    body: dict[str, Any] = {"gracePeriodSeconds": 0}
    if meta.get("uid"):
        body["preconditions"] = {"uid": meta["uid"]}
    if propagation_policy:
        body["propagationPolicy"] = propagation_policy
    await client.request(
        "DELETE", f"{collection_path}/{meta['name']}", body=body, allow_not_found=True
    )


def _quota_units(resource: str, quantity: Any) -> int:
    if resource == "cpu":
        return round(1000 * parse_cpu_cores(quantity))
    if resource == "memory":
        return round(1024**2 * parse_memory_mib(quantity))
    return round(parse_cpu_cores(quantity))


def _pool_quotas(
    nodes: list[dict[str, Any]], pods: list[dict[str, Any]]
) -> dict[str, dict[str, int]]:
    pools_by_node = {}
    totals: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for node in nodes:
        if not is_simulator_node(node) or object_meta(node).get("deletionTimestamp"):
            continue
        pool = object_labels(node).get("kube-sim.io/node-pool")
        if not pool:
            continue
        pools_by_node[object_meta(node)["name"]] = pool
        status = node.get("status") or {}
        for resource, quantity in (status.get("allocatable") or status.get("capacity") or {}).items():
            if resource in {"cpu", "memory"} or resource.startswith("nvidia.com/"):
                totals[pool][resource] += _quota_units(resource, quantity)

    for pod in pods:
        spec = pod.get("spec") or {}
        pool = pools_by_node.get(spec.get("nodeName"))
        if not pool or object_labels(pod).get(QUEUE_LABEL) or object_meta(pod).get("deletionTimestamp"):
            continue
        if (pod.get("status") or {}).get("phase") in {"Failed", "Succeeded"}:
            continue
        for container in spec.get("containers") or []:
            resources = container.get("resources") or {}
            requests = {**(resources.get("limits") or {}), **(resources.get("requests") or {})}
            for resource, quantity in requests.items():
                if resource in totals[pool]:
                    totals[pool][resource] -= _quota_units(resource, quantity)
    return totals


async def sync_queue_quotas(
    client: AsyncK8sClient, nodes: list[dict[str, Any]], pods: list[dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Recompute seed-owned quotas using the seeder's 60/30/remainder split."""
    path, version, kind = RESOURCES["queues"]
    response = await client.request("GET", path, allow_not_found=True)
    queues = (response or {}).get("items") or []
    totals = _pool_quotas(nodes, pods)
    updated = []
    for queue in queues:
        name = object_meta(queue)["name"]
        spec = queue.get("spec") or {}
        if name not in {"cq-training", "cq-inference", "cq-opportunistic"} or spec.get("cohortName") != "gpu-fleet":
            continue
        groups = spec.get("resourceGroups") or []
        changed = False
        for group in groups:
            for flavor in group.get("flavors") or []:
                pool = flavor["name"].removeprefix("rf-")
                for resource in flavor.get("resources") or []:
                    key = resource["name"]
                    total = max(0, totals.get(pool, {}).get(key, 0))
                    training, inference = total * 60 // 100, total * 30 // 100
                    quota = {"cq-training": training, "cq-inference": inference,
                             "cq-opportunistic": total - training - inference}[name]
                    quantity = str(quota) if key != "cpu" else f"{quota}m"
                    if _quota_units(key, resource.get("nominalQuota", 0)) != quota:
                        resource["nominalQuota"] = quantity
                        changed = True
        if changed:
            queue = await client.request(
                "PATCH", f"{path}/{name}", body={"spec": {"resourceGroups": groups}},
                merge_patch=True, allow_not_found=True,
            )
        if queue is not None:
            updated.append(queue)
    return resource_store(updated, api_version=version, kind=kind)


async def read_cluster(
    client: AsyncK8sClient,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    nodes, pods = await asyncio.gather(
        client.list_collection(NODE_PATH),
        client.request("GET", POD_PATH, allow_not_found=True),
    )
    return nodes[0], (pods or {}).get("items", [])


async def preflight_restore(
    client: AsyncK8sClient,
    saved_nodes: dict[str, dict[str, Any]],
    saved_pods: dict[str, dict[str, Any]],
    current_nodes: list[dict[str, Any]],
    current_pods: list[dict[str, Any]],
) -> None:
    for node in current_nodes:
        name = node["metadata"]["name"]
        if name in saved_nodes and not is_simulator_node(node):
            raise HTTPException(status_code=409, detail=f"Node {name} is outside the simulator scope")
    for pod in current_pods:
        name = pod["metadata"]["name"]
        if name in saved_pods and not is_simulator_pod(pod):
            raise HTTPException(status_code=409, detail=f"Pod {name} is outside the simulator scope")

    await _for_resources(list(saved_nodes.values()), lambda node: create_node(client, node, dry_run=True))
    # A saved scenario with workloads needs a namespace for Kubernetes admission.
    if saved_pods and await client.request("GET", NAMESPACE_PATH, allow_not_found=True) is None:
        await client.request(
            "POST", "/api/v1/namespaces",
            body={"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": WORKLOAD_NAMESPACE}},
        )
    await _for_resources(list(saved_pods.values()), lambda pod: create_pod(client, pod, dry_run=True))


async def replace_cluster(
    client: AsyncK8sClient,
    saved_nodes: dict[str, dict[str, Any]],
    saved_pods: dict[str, dict[str, Any]],
    current_nodes: list[dict[str, Any]],
    current_pods: list[dict[str, Any]],
    preset: str | None,
) -> None:
    pods = [pod for pod in current_pods if is_simulator_pod(pod)]
    nodes = [node for node in current_nodes if is_simulator_node(node)]
    await _for_resources(pods, lambda pod: delete_resource(client, POD_PATH, pod))
    await _for_resources(nodes, lambda node: delete_resource(client, NODE_PATH, node))

    for _ in range(60):
        nodes, pods = await read_cluster(client)
        if not any(map(is_simulator_node, nodes)) and not any(map(is_simulator_pod, pods)):
            break
        await asyncio.sleep(0.15)
    else:
        raise HTTPException(status_code=409, detail="Current scenario resources are still terminating")

    await _for_resources(list(saved_nodes.values()), lambda node: create_node(client, node))
    await mark_scenario(client, preset)
    running = [pod for pod in saved_pods.values() if pod["spec"].get("nodeName")]
    queued = [pod for pod in saved_pods.values() if not pod["spec"].get("nodeName")]
    await _for_resources(running, lambda pod: create_pod(client, pod))
    await _for_resources(queued, lambda pod: create_pod(client, pod))
