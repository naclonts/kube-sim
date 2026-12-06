"""Read scheduling state from the live controller, admission, and queue objects."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.config import WORKLOAD_NAMESPACE
from app.k8s_parser import ParsedPod, parse_controller_templates, parse_cpu_cores, parse_mig_profile_spec
from app.schemas import (
    ControllerKind,
    PodSetSchedulingAssignment,
    QueueSummary,
    SchedulingCondition,
    SchedulingObjectRef,
    SchedulingStrategyId,
    SchedulingStrategyInfo,
    WorkloadSchedulingDetails,
)

NATIVE_API = "scheduling.k8s.io/v1alpha2"
KUEUE_API = "kueue.x-k8s.io/v1beta2"
QUEUE_LABEL = "kueue.x-k8s.io/queue-name"
WORKLOAD_LABEL = "kube-sim.io/workload-id"
STRATEGY_LABEL = "kube-sim.io/strategy"
STRATEGIES = [
    SchedulingStrategyInfo(strategyId="kueue", title="Kueue",
                           description="Cohort quota admission and topology-aware scheduling"),
    SchedulingStrategyInfo(strategyId="k8s-native", title="K8s Native Gang",
                           description="Atomic scheduling through Kubernetes PodGroups"),
    SchedulingStrategyInfo(strategyId="raw", title="Raw",
                           description="Independent placement by kube-scheduler"),
]

_NAMESPACE = f"namespaces/{WORKLOAD_NAMESPACE}"
RESOURCES = {
    "jobs": (f"/apis/batch/v1/{_NAMESPACE}/jobs", "batch/v1", "Job"),
    "jobsets": (f"/apis/jobset.x-k8s.io/v1alpha2/{_NAMESPACE}/jobsets",
                "jobset.x-k8s.io/v1alpha2", "JobSet"),
    "deployments": (f"/apis/apps/v1/{_NAMESPACE}/deployments", "apps/v1", "Deployment"),
    "podgroups": (f"/apis/{NATIVE_API}/{_NAMESPACE}/podgroups", NATIVE_API, "PodGroup"),
    "admissions": (f"/apis/{KUEUE_API}/{_NAMESPACE}/workloads", KUEUE_API, "Workload"),
    "queues": (f"/apis/{KUEUE_API}/clusterqueues", KUEUE_API, "ClusterQueue"),
    "localqueues": (f"/apis/{KUEUE_API}/{_NAMESPACE}/localqueues", KUEUE_API, "LocalQueue"),
    "flavors": (f"/apis/{KUEUE_API}/resourceflavors", KUEUE_API, "ResourceFlavor"),
}
CONTROLLER_COLLECTIONS = ("jobs", "jobsets", "deployments")


def object_meta(resource: dict[str, Any]) -> dict[str, Any]:
    return resource.get("metadata") or {}


def object_labels(resource: dict[str, Any]) -> dict[str, str]:
    return object_meta(resource).get("labels") or {}


def owner_references(resource: dict[str, Any]) -> list[dict[str, Any]]:
    return object_meta(resource).get("ownerReferences") or []


def resource_store(
    resources: list[dict[str, Any]], *, api_version: str = "", kind: str = ""
) -> dict[str, dict[str, Any]]:
    store = {}
    for item in resources:
        name = object_meta(item).get("name")
        if name:
            if kind:
                item = {"apiVersion": api_version, "kind": kind, **item}
            store[name] = item
    return store


def _conditions(resource: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["type"]: c for c in (resource.get("status") or {}).get("conditions") or []
            if c.get("type")}


def _status(condition: dict[str, Any], value: str) -> bool:
    return str(condition.get("status", "")).lower() == value.lower()


@dataclass(slots=True)
class WorkloadScheduling:
    kind: ControllerKind = "Pod"
    strategy: SchedulingStrategyId = "kueue"
    queue_name: str | None = None
    admission_status: str | None = None
    message: str | None = None
    gang_min_count: int | None = None
    desired_pods: int = 0
    controller: dict[str, Any] | None = None
    podgroup: dict[str, Any] | None = None
    admission: dict[str, Any] | None = None
    related_objects: list[dict[str, Any]] = field(default_factory=list)
    details: WorkloadSchedulingDetails | None = None


def _workload_id(controller: dict[str, Any]) -> str:
    return object_labels(controller).get(WORKLOAD_LABEL) or object_meta(controller)["name"]


def _terminal(controller: dict[str, Any]) -> bool:
    status = controller.get("status") or {}
    return bool(status.get("terminalState")) or any(
        _status(condition, "true") for name, condition in _conditions(controller).items()
        if name in {"Complete", "Completed", "Failed"}
    )


def build_scheduling_state(
    resources: dict[str, dict[str, dict[str, Any]]],
    raw_pods: dict[str, dict[str, Any]],
    pods: list[ParsedPod],
    active_strategy: SchedulingStrategyId,
) -> tuple[dict[str, WorkloadScheduling], list[ParsedPod]]:
    """Associate observed pods with controllers and create blueprints for suspended jobs."""
    jobs = resources["jobs"]
    jobsets = resources["jobsets"]
    deployments = resources["deployments"]
    groups = resources["podgroups"]

    controllers = {
        _workload_id(controller): controller
        for collection in CONTROLLER_COLLECTIONS for controller in resources[collection].values()
        if not object_meta(controller).get("deletionTimestamp") and not _terminal(controller)
    }
    admissions_by_uid = {}
    admissions_by_owner = {}
    for admission in resources["admissions"].values():
        if object_meta(admission).get("deletionTimestamp"):
            continue
        for ref in owner_references(admission):
            if ref.get("uid"):
                admissions_by_uid[ref["uid"]] = admission
            if ref.get("kind") in {"Job", "JobSet", "Deployment"} and ref.get("name"):
                admissions_by_owner[(ref["kind"], ref["name"])] = admission

    samples = {}
    podgroups_by_workload = {}
    preempted_by_workload = {}
    for pod in pods:
        raw = raw_pods[pod.name]
        sample_refs = owner_references(raw)
        labels = object_labels(raw)
        if not labels.get(WORKLOAD_LABEL):
            # JobSet owns child Jobs. Their pods otherwise look like separate Jobs.
            for ref in sample_refs:
                job = jobs.get(ref.get("name")) if ref.get("kind") == "Job" else None
                if job is not None:
                    parent = next(
                        (jobsets.get(owner.get("name")) for owner in owner_references(job)
                         if owner.get("kind") == "JobSet"), None
                    )
                    if parent is not None:
                        pod.workload_id = _workload_id(parent)
                        break
        samples.setdefault(pod.workload_id, (pod, labels, sample_refs))
        if pod.preempted:
            preempted_by_workload[pod.workload_id] = pod
        if pod.pod_group_name and pod.pod_group_name in groups:
            podgroups_by_workload[pod.workload_id] = groups[pod.pod_group_name]

    for group in groups.values():
        workload_id = object_labels(group).get(WORKLOAD_LABEL)
        if workload_id:
            podgroups_by_workload.setdefault(workload_id, group)

    states = {}
    virtual_pods = []
    for workload_id in dict.fromkeys([*samples, *controllers]):
        controller = controllers.get(workload_id)
        pod, pod_labels, pod_owners = samples.get(workload_id, (None, {}, []))
        controller_labels = object_labels(controller) if controller else {}
        strategy = controller_labels.get(STRATEGY_LABEL) or pod_labels.get(STRATEGY_LABEL)
        if strategy not in {"kueue", "k8s-native", "raw"}:
            strategy = active_strategy
        state = WorkloadScheduling(
            kind=controller["kind"] if controller else _pod_controller_kind(pod_owners),
            strategy=strategy,
            queue_name=controller_labels.get(QUEUE_LABEL) or pod_labels.get(QUEUE_LABEL),
            controller=controller,
            podgroup=podgroups_by_workload.get(workload_id),
        )
        if controller is not None:
            metadata = object_meta(controller)
            state.admission = admissions_by_uid.get(metadata.get("uid"))
            if state.admission is None:
                candidate = admissions_by_owner.get((state.kind, metadata["name"]))
                # Name matching also supports objects without a UID in demo fixtures.
                if candidate is not None and (
                    not metadata.get("uid") or any(not ref.get("uid") for ref in owner_references(candidate))
                ):
                    state.admission = candidate
            if state.admission is not None:
                state.queue_name = (state.admission.get("spec") or {}).get("queueName") or state.queue_name

        if state.queue_name:
            state.strategy = "kueue"
            _set_kueue_status(state)
        if state.podgroup:
            state.strategy = "k8s-native"
            _set_native_status(state)
        _attach_scheduling_details(state, resources)
        preempted_pod = preempted_by_workload.get(workload_id)
        if preempted_pod and state.admission_status != "Preempted":
            state.admission_status = "Preempted"
            state.message = preempted_pod.scheduler_message or "Kubernetes preempted a pod from this workload."

        if (pod is None and controller and state.kind in {"Job", "JobSet"}
                and state.strategy == "kueue"
                and ((controller.get("spec") or {}).get("suspend") or state.admission is not None)):
            blueprints = parse_controller_templates(controller, workload_id)
            state.desired_pods = sum(count for _, count in blueprints)
            virtual_pods.extend(blueprint for blueprint, _ in blueprints)
        states[workload_id] = state

    return states, virtual_pods


def _pod_controller_kind(refs: list[dict[str, Any]]) -> ControllerKind:
    kind = next((ref.get("kind") for ref in refs if ref.get("controller")), None)
    if kind is None and refs:
        kind = refs[0].get("kind")
    if kind in {"Job", "JobSet", "Deployment"}:
        return kind
    if kind == "ReplicaSet":
        return "Deployment"
    return "Pod"


def _set_kueue_status(state: WorkloadScheduling) -> None:
    conditions = _conditions(state.admission or {})
    for condition_name in ("Preempted", "Evicted"):
        condition = conditions.get(condition_name, {})
        if _status(condition, "true"):
            state.admission_status = "Preempted"
            state.message = condition.get("message") or condition.get("reason")
            return
    admitted = conditions.get("Admitted", {})
    ready = conditions.get("PodsReady", {})
    if _status(admitted, "true"):
        state.admission_status = "PodsReadyWait" if _status(ready, "false") else "Admitted"
        state.message = ready.get("message") if state.admission_status == "PodsReadyWait" else None
    else:
        state.admission_status = "QuotaQueued"
        condition = conditions.get("QuotaReserved", {})
        if _status(condition, "true"):
            condition = admitted
        state.message = condition.get("message") or condition.get("reason")


def _set_native_status(state: WorkloadScheduling) -> None:
    group = state.podgroup or {}
    state.gang_min_count = ((group.get("spec") or {}).get("schedulingPolicy") or {}).get(
        "gang", {}
    ).get("minCount")
    if state.gang_min_count:
        scheduled = _conditions(group).get("PodGroupScheduled", {})
        state.admission_status = "GangScheduled" if _status(scheduled, "true") else "GangWaiting"
        state.message = scheduled.get("message") or scheduled.get("reason")


def _attach_scheduling_details(
    state: WorkloadScheduling, resources: dict[str, dict[str, dict[str, Any]]]
) -> None:
    if not (state.admission or state.queue_name or state.podgroup):
        return

    admission_status = (state.admission or {}).get("status") or {}
    admission = admission_status.get("admission") or {}
    local_queue = resources.get("localqueues", {}).get(state.queue_name or "")
    cluster_queue_name = admission.get("clusterQueue") or ((local_queue or {}).get("spec") or {}).get("clusterQueue")
    cluster_queue = resources.get("queues", {}).get(cluster_queue_name or "")
    objects = [state.controller, state.admission, local_queue, cluster_queue, state.podgroup]
    assignments = []
    flavor_names: set[str] = set()
    for assignment in admission.get("podSetAssignments") or []:
        flavors = assignment.get("flavors") or {}
        topology = assignment.get("topologyAssignment") or {}
        assignments.append(PodSetSchedulingAssignment(
            name=assignment["name"],
            flavors=flavors,
            topologyLevels=topology.get("levels") or [],
            topologyDomains=_topology_domains(topology),
        ))
        flavor_names.update(flavors.values())
    objects.extend(resources.get("flavors", {}).get(name) for name in sorted(flavor_names))

    refs = []
    for obj in objects:
        if not obj:
            continue
        meta = object_meta(obj)
        if obj.get("apiVersion") and obj.get("kind") and meta.get("name"):
            state.related_objects.append(obj)
            refs.append(SchedulingObjectRef(
                apiVersion=obj["apiVersion"], kind=obj["kind"], name=meta["name"],
                namespace=meta.get("namespace"),
            ))
    conditions = _conditions(state.admission or state.podgroup or {})
    if conditions or assignments or refs:
        state.details = WorkloadSchedulingDetails(
            conditions=[
                SchedulingCondition(type=name, status=c["status"], reason=c.get("reason"), message=c.get("message"))
                for name, c in conditions.items() if c.get("status")
            ],
            assignments=assignments,
            objects=refs,
        )


def _topology_domains(topology: dict[str, Any]) -> list[dict[str, Any]]:
    if "domains" in topology:
        return topology["domains"]
    domains = []
    for topology_slice in topology.get("slices") or []:
        domain_count = topology_slice["domainCount"]
        pod_counts = topology_slice["podCounts"]
        counts = pod_counts.get("individual") or [pod_counts.get("universal")] * domain_count
        values_per_level = []
        for level in topology_slice["valuesPerLevel"]:
            if "universal" in level:
                values_per_level.append([level["universal"]] * domain_count)
            else:
                individual = level["individual"]
                prefix = individual.get("prefix", "")
                suffix = individual.get("suffix", "")
                values_per_level.append([f"{prefix}{root}{suffix}" for root in individual["roots"]])
        domains.extend(
            {"count": count, "values": list(values)}
            for count, values in zip(counts, zip(*values_per_level))
        )
    return domains


def _gpu_weight(resource: str) -> float:
    if resource == "nvidia.com/gpu":
        return 1.0
    if resource == "nvidia.com/gpu.shared":
        return 0.25
    if resource.startswith("nvidia.com/mig-"):
        return parse_mig_profile_spec(resource.removeprefix("nvidia.com/mig-"))[0]
    return 0.0


def summarize_queues(
    queues: dict[str, dict[str, Any]], localqueues: dict[str, dict[str, Any]]
) -> list[QueueSummary]:
    by_cluster_queue = {
        (queue.get("spec") or {}).get("clusterQueue"): name
        for name, queue in sorted(localqueues.items(), reverse=True)
    }
    summaries = []
    for name, queue in queues.items():
        spec = queue.get("spec") or {}
        status = queue.get("status") or {}
        if name not in by_cluster_queue and not name.startswith("cq-"):
            continue
        nominal = sum(
            parse_cpu_cores(resource.get("nominalQuota")) * weight
            for group in spec.get("resourceGroups") or []
            for flavor in group.get("flavors") or []
            for resource in flavor.get("resources") or []
            if (weight := _gpu_weight(resource["name"]))
        )
        usage = [
            (resource, weight)
            for flavor in status.get("flavorsUsage") or []
            for resource in flavor.get("resources") or []
            if (weight := _gpu_weight(resource["name"]))
        ]
        summaries.append(QueueSummary(
            name=name,
            localQueueName=by_cluster_queue.get(name, f"lq-{name.removeprefix('cq-')}"),
            cohort=spec.get("cohortName"),
            pendingWorkloads=status.get("pendingWorkloads", 0),
            admittedWorkloads=status.get("admittedWorkloads", 0),
            quotaGpuAllocated=round(sum(parse_cpu_cores(r.get("total")) * w for r, w in usage), 2),
            quotaGpuNominal=round(nominal, 2),
            borrowedGpu=round(sum(parse_cpu_cores(r.get("borrowed")) * w for r, w in usage), 2),
        ))
    rank = {name: index for index, name in enumerate(("cq-training", "cq-inference", "cq-opportunistic"))}
    return sorted(summaries, key=lambda queue: (rank.get(queue.name, len(rank)), queue.name))
