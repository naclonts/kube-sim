from __future__ import annotations

import asyncio

from kube_sim_seeder.k8s_client import AsyncK8sClient
from kube_sim_seeder.strategies.common import (
    SchedulingStrategyDriver,
    WorkloadSpec,
    controller_manifest,
    job_spec,
)

NATIVE_API = "scheduling.k8s.io/v1alpha2"


class KubernetesNativeStrategy(SchedulingStrategyDriver):
    strategy_id = "k8s-native"

    async def submit_workload(
        self, client: AsyncK8sClient, namespace: str, workload: WorkloadSpec, *, incoming: bool
    ) -> None:
        if not workload.gang:
            await super().submit_workload(client, namespace, workload, incoming=incoming)
            return

        group_name = f"{workload.workload_id}-workers"
        namespace_path = f"/apis/{NATIVE_API}/namespaces/{namespace}"
        policy = {"gang": {"minCount": workload.replicas}}
        await client.request("POST", f"{namespace_path}/workloads", body=controller_manifest(
            NATIVE_API, "Workload", workload, namespace,
            {"podGroupTemplates": [{"name": "workers", "schedulingPolicy": policy}]},
        ))
        await client.request("POST", f"{namespace_path}/podgroups", body=controller_manifest(
            NATIVE_API, "PodGroup", workload, namespace, {
                "podGroupTemplateRef": {
                    "workload": {
                        "workloadName": workload.workload_id,
                        "podGroupTemplateName": "workers",
                    },
                },
                "schedulingPolicy": policy,
            },
            name=group_name,
        ))

        spec = job_spec(workload.template, workload.replicas, indexed=True)
        spec["template"]["spec"]["schedulingGroup"] = {"podGroupName": group_name}
        job = await client.request(
            "POST", f"/apis/batch/v1/namespaces/{namespace}/jobs",
            body=controller_manifest("batch/v1", "Job", workload, namespace, spec),
        )
        owner_reference = [{
            "apiVersion": "batch/v1",
            "kind": "Job",
            "name": job["metadata"]["name"],
            "uid": job["metadata"]["uid"],
            "controller": True,
            "blockOwnerDeletion": True,
        }]
        await asyncio.gather(*(
            client.request(
                "PATCH", f"{namespace_path}/{resource}/{name}",
                body={"metadata": {"ownerReferences": owner_reference}},
                content_type="application/merge-patch+json",
            )
            for resource, name in (
                ("workloads", workload.workload_id), ("podgroups", group_name)
            )
        ))
