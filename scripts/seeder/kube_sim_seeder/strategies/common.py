from __future__ import annotations

import asyncio
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from kube_sim_seeder.k8s_client import AsyncK8sClient
from kube_sim_seeder.scenarios import ScenarioPlan

WORKLOAD_ID = "kube-sim.io/workload-id"
WORKLOAD_TYPE = "kube-sim.io/workload-type"
PRIORITY_CLASS = "kube-sim.io/priority-class"
STRATEGY = "kube-sim.io/strategy"
MANAGED = "kube-sim.io/managed"
QUEUE_NAME = "kueue.x-k8s.io/queue-name"
SCHEDULERS = {"spread": "default-scheduler", "binpack": "binpack-scheduler"}
BATCH_TYPES = {"pretraining", "finetuning", "inference-batch", "cpu-preprocess"}
COMPARISON_WORKLOAD = "wl-gang-llama4-405b-pretrain"


@dataclass
class WorkloadSpec:
    workload_id: str
    replicas: int
    template: dict[str, Any]

    @property
    def labels(self) -> dict[str, str]:
        return self.template["metadata"]["labels"]

    @property
    def gang(self) -> bool:
        return self.replicas > 1 and "kube-sim.io/gang-id" in self.labels

    @property
    def batch(self) -> bool:
        return self.gang or self.labels[WORKLOAD_TYPE] in BATCH_TYPES


def configure_pod(pod: dict[str, Any], strategy: str, scoring: str) -> None:
    labels = pod["metadata"]["labels"]
    labels.update({STRATEGY: strategy, MANAGED: "true"})
    priority = labels[PRIORITY_CLASS]
    if priority == "spot-opportunistic":
        priority = "spot"
    if labels[WORKLOAD_ID] == COMPARISON_WORKLOAD:
        priority = "critical-nonpreempting"
    pod["spec"].update(
        schedulerName=SCHEDULERS[scoring],
        priorityClassName=f"kube-sim-{priority}",
    )


def group_workloads(
    pods: list[dict[str, Any]], strategy: str, scoring: str
) -> list[WorkloadSpec]:
    replicas = Counter(pod["metadata"]["labels"][WORKLOAD_ID] for pod in pods)
    workload_specs = {}
    for pod in pods:
        metadata = pod["metadata"]
        workload_id = metadata["labels"][WORKLOAD_ID]
        template = deepcopy({
            "metadata": {
                "labels": metadata["labels"],
                "annotations": metadata["annotations"],
            },
            "spec": pod["spec"],
        })
        configure_pod(template, strategy, scoring)
        existing = workload_specs.get(workload_id)
        if existing:
            if existing.template != template:
                raise ValueError(f"Workload {workload_id} has inconsistent pod blueprints")
            continue
        workload_specs[workload_id] = WorkloadSpec(workload_id, replicas[workload_id], template)
    return list(workload_specs.values())


def controller_manifest(
    api_version: str,
    kind: str,
    workload: WorkloadSpec,
    namespace: str,
    spec: dict[str, Any],
    *,
    name: str | None = None,
) -> dict[str, Any]:
    return {
        "apiVersion": api_version,
        "kind": kind,
        "metadata": {
            "name": name or workload.workload_id,
            "namespace": namespace,
            "labels": workload.labels.copy(),
        },
        "spec": spec,
    }


def job_spec(
    template: dict[str, Any], replicas: int, *, indexed: bool = False
) -> dict[str, Any]:
    template = deepcopy(template)
    template["spec"]["restartPolicy"] = "Never"
    return {
        "parallelism": replicas,
        "completions": replicas,
        "completionMode": "Indexed" if indexed else "NonIndexed",
        "template": template,
    }


async def submit_standard_workload(
    client: AsyncK8sClient, namespace: str, workload: WorkloadSpec
) -> None:
    if workload.batch:
        manifest = controller_manifest(
            "batch/v1", "Job", workload, namespace, job_spec(workload.template, workload.replicas)
        )
        path = f"/apis/batch/v1/namespaces/{namespace}/jobs"
    else:
        manifest = controller_manifest(
            "apps/v1", "Deployment", workload, namespace, {
                "replicas": workload.replicas,
                "selector": {"matchLabels": {WORKLOAD_ID: workload.workload_id}},
                "template": workload.template,
            }
        )
        path = f"/apis/apps/v1/namespaces/{namespace}/deployments"
    await client.request("POST", path, body=manifest)


class SchedulingStrategyDriver:
    required_profile = "default"
    strategy_id: str

    async def setup_cluster_objects(
        self, client: AsyncK8sClient, plan: ScenarioPlan, namespace: str,
        bound_pods: list[dict[str, Any]],
    ) -> None:
        pass

    async def submit_workloads(
        self, client: AsyncK8sClient, namespace: str, pods: list[dict[str, Any]],
        scoring: str, *, incoming: bool = False,
    ) -> None:
        workloads = group_workloads(pods, self.strategy_id, scoring)
        await asyncio.gather(*(
            self.submit_workload(client, namespace, workload, incoming=incoming)
            for workload in workloads
        ))

    async def submit_workload(
        self, client: AsyncK8sClient, namespace: str, workload: WorkloadSpec, *, incoming: bool
    ) -> None:
        await submit_standard_workload(client, namespace, workload)
