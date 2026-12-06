"""Apply scenario changes to the simulator-owned resources in the live KWOK cluster."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException

from app.config import WORKLOAD_NAMESPACE
from app.k8s_client import AsyncK8sClient
from app.scenario_files import is_simulator_node, is_simulator_pod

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
    client: AsyncK8sClient, collection_path: str, resource: dict[str, Any]
) -> None:
    meta = resource["metadata"]
    body: dict[str, Any] = {"gracePeriodSeconds": 0}
    if meta.get("uid"):
        body["preconditions"] = {"uid": meta["uid"]}
    await client.request(
        "DELETE", f"{collection_path}/{meta['name']}", body=body, allow_not_found=True
    )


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
