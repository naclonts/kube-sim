from __future__ import annotations

import asyncio
from collections import Counter
from copy import deepcopy
from typing import Any

from kube_sim_seeder.k8s_client import AsyncK8sClient
from kube_sim_seeder.scenarios import ScenarioPlan
from kube_sim_seeder.strategies.common import (
    COMPARISON_WORKLOAD,
    MANAGED,
    PRIORITY_CLASS,
    QUEUE_NAME,
    WORKLOAD_TYPE,
    SchedulingStrategyDriver,
    WorkloadSpec,
    controller_manifest,
    job_spec,
)

KUEUE_API = "kueue.x-k8s.io/v1beta2"
JOBSET_API = "jobset.x-k8s.io/v1alpha2"
TOPOLOGY_NAME = "kube-sim-fabric"
COHORT_NAME = "gpu-fleet"
TEAMS = ("training", "inference", "opportunistic")
FLAVORS = {
    "cpu-standard": "NONE",
    "h100-whole": "NVIDIA-H100-80GB",
    "a100-whole": "NVIDIA-A100-80GB",
    "a100-mig": "NVIDIA-A100-80GB",
    "l40s-whole": "NVIDIA-L40S-48GB",
    "l4-shared": "NVIDIA-L4-24GB",
}
RESOURCES = (
    "cpu", "memory", "nvidia.com/gpu", "nvidia.com/gpu.shared",
    "nvidia.com/mig-1g.10gb", "nvidia.com/mig-2g.20gb",
    "nvidia.com/mig-3g.40gb", "nvidia.com/mig-7g.80gb",
)
TOPOLOGY_LEVELS = (
    "topology.kubernetes.io/zone", "kube-sim.io/spine",
    "topology.kubernetes.io/rack", "kubernetes.io/hostname",
)


def resource_amount(resource: str, quantity: str) -> int:
    # The simulator emits CPU cores/millicores, binary memory quantities and integer GPUs.
    raw = str(quantity)
    if resource == "cpu":
        return int(raw[:-1]) if raw.endswith("m") else int(raw) * 1000
    for power, suffix in enumerate(("Ki", "Mi", "Gi", "Ti", "Pi", "Ei"), start=1):
        if raw.endswith(suffix):
            return int(raw[:-2]) * 1024 ** power
    return int(raw)


def available_capacity(
    plan: ScenarioPlan, bound_pods: list[dict[str, Any]]
) -> dict[str, Counter[str]]:
    capacity = {pool: Counter() for pool in FLAVORS}
    node_pools = {node.name: node.pool for node in plan.nodes}
    for node in plan.nodes:
        capacity[node.pool].update({
            name: resource_amount(name, amount)
            for name, amount in node.capacity.items() if name in RESOURCES
        })
    for pod in bound_pods:
        pool = node_pools.get(pod["spec"].get("nodeName"))
        if pool is None or pod["metadata"].get("labels", {}).get(QUEUE_NAME):
            continue
        if pod.get("status", {}).get("phase") in {"Succeeded", "Failed"}:
            continue
        for container in pod["spec"]["containers"]:
            capacity[pool].subtract({
                name: resource_amount(name, amount)
                for name, amount in container.get("resources", {}).get("requests", {}).items()
                if name in RESOURCES
            })
    return capacity


def split_quota(total: int) -> tuple[int, int, int]:
    total = max(total, 0)
    training = total * 60 // 100
    inference = total * 30 // 100
    return training, inference, total - training - inference


def kueue_manifest(
    kind: str, name: str, spec: dict[str, Any], *, namespace: str | None = None
) -> dict[str, Any]:
    metadata: dict[str, Any] = {"name": name, "labels": {MANAGED: "true"}}
    if namespace is not None:
        metadata["namespace"] = namespace
    return {"apiVersion": KUEUE_API, "kind": kind, "metadata": metadata, "spec": spec}


def queue_team(workload: WorkloadSpec) -> str:
    if (
        workload.labels[PRIORITY_CLASS] == "spot-opportunistic"
        or workload.template["metadata"]["annotations"].get("kube-sim.io/util-profile") == "idle-hoarder"
    ):
        return "opportunistic"
    if workload.labels[WORKLOAD_TYPE] in {"pretraining", "finetuning"}:
        return "training"
    return "inference"


def tas_job_spec(template: dict[str, Any], replicas: int) -> dict[str, Any]:
    spec = job_spec(template, replicas, indexed=True)
    # TAS uses Job completion indices. Keep the active PodSet size at parallelism,
    # and avoid qualifying for WorkloadWithJob's automatic, fixed-size native gang.
    spec["completions"] = replicas + 1
    return spec


class KueueStrategy(SchedulingStrategyDriver):
    strategy_id = "kueue"

    async def setup_cluster_objects(
        self, client: AsyncK8sClient, plan: ScenarioPlan, namespace: str,
        bound_pods: list[dict[str, Any]],
    ) -> None:
        api = f"/apis/{KUEUE_API}"
        await client.request("POST", f"{api}/topologies", body=kueue_manifest(
            "Topology", TOPOLOGY_NAME,
            {"levels": [{"nodeLabel": label} for label in TOPOLOGY_LEVELS]},
        ))
        await asyncio.gather(*(
            client.request("POST", f"{api}/resourceflavors", body=kueue_manifest(
                "ResourceFlavor", f"rf-{pool}", {
                    "nodeLabels": {"kube-sim.io/node-pool": pool, "nvidia.com/gpu.product": sku},
                    "nodeTaints": [
                        {"key": "nvidia.com/gpu", "value": "present", "effect": "NoSchedule"}
                    ] if pool != "cpu-standard" else [],
                    "topologyName": TOPOLOGY_NAME,
                }
            ))
            for pool, sku in FLAVORS.items()
        ))

        quotas = available_capacity(plan, bound_pods)
        for index, team in enumerate(TEAMS):
            flavors = []
            for pool, resources in quotas.items():
                flavor_resources = []
                for resource in RESOURCES:
                    amount = split_quota(resources[resource])[index]
                    flavor_resources.append({
                        "name": resource,
                        "nominalQuota": f"{amount}m" if resource == "cpu" else str(amount),
                    })
                flavors.append({"name": f"rf-{pool}", "resources": flavor_resources})

            spec: dict[str, Any] = {
                "cohortName": COHORT_NAME,
                "namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": namespace}},
                "resourceGroups": [{"coveredResources": list(RESOURCES), "flavors": flavors}],
            }
            if team in {"training", "inference"}:
                spec["preemption"] = {
                    "withinClusterQueue": "LowerPriority",
                    "reclaimWithinCohort": "Any",
                    "borrowWithinCohort": {"policy": "LowerPriority"},
                }
            await client.request(
                "POST", f"{api}/clusterqueues", body=kueue_manifest("ClusterQueue", f"cq-{team}", spec)
            )
            await client.request(
                "POST", f"{api}/namespaces/{namespace}/localqueues",
                body=kueue_manifest(
                    "LocalQueue", f"lq-{team}", {"clusterQueue": f"cq-{team}"}, namespace=namespace
                ),
            )

    async def submit_workload(
        self, client: AsyncK8sClient, namespace: str, workload: WorkloadSpec, *, incoming: bool
    ) -> None:
        if incoming:
            await super().submit_workload(client, namespace, workload, incoming=incoming)
            return

        queue = f"lq-{queue_team(workload)}"
        template = deepcopy(workload.template)
        template["metadata"]["labels"][QUEUE_NAME] = queue
        selector = template["spec"].get("nodeSelector", {})
        annotations = template["metadata"]["annotations"]
        for label in reversed(TOPOLOGY_LEVELS):
            if label in selector:
                annotations["kueue.x-k8s.io/podset-required-topology"] = label
                break
        else:
            annotations["kueue.x-k8s.io/podset-preferred-topology"] = "kubernetes.io/hostname"

        if workload.workload_id == COMPARISON_WORKLOAD:
            spec = {
                "suspend": True,
                "replicatedJobs": [
                    {"name": role, "replicas": 1, "template": {"spec": tas_job_spec(template, count)}}
                    for role, count in (("leader", 1), ("workers", workload.replicas - 1))
                ],
            }
            manifest = controller_manifest(JOBSET_API, "JobSet", workload, namespace, spec)
            path = f"/apis/{JOBSET_API}/namespaces/{namespace}/jobsets"
        else:
            spec = tas_job_spec(template, workload.replicas)
            spec["suspend"] = True
            manifest = controller_manifest("batch/v1", "Job", workload, namespace, spec)
            path = f"/apis/batch/v1/namespaces/{namespace}/jobs"
        manifest["metadata"]["labels"][QUEUE_NAME] = queue
        await client.request("POST", path, body=manifest)
