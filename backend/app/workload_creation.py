"""Build and validate the simulator controllers submitted by Add Workload."""

from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
from typing import Any, get_args

import yaml
from pydantic import ValidationError
from yaml.events import AliasEvent

from app.config import WORKLOAD_NAMESPACE
from app.k8s_client import AsyncK8sClient
from app.scenario_cluster import delete_resource
from app.scheduling import NATIVE_API, QUEUE_LABEL, RESOURCES, STRATEGY_LABEL, WORKLOAD_LABEL
from app.schemas import (
    SchedulingStrategyId,
    ScoringProfileId,
    WorkloadCreateRequest,
    WorkloadForm,
    WorkloadGpuResource,
    WorkloadPreview,
)

PAUSE_IMAGE = "registry.k8s.io/pause:3.10"
MANAGED_LABEL = "kube-sim.io/managed"
PRIORITY_LABEL = "kube-sim.io/priority-class"
TYPE_LABEL = "kube-sim.io/workload-type"
PROFILE_ANNOTATION = "kube-sim.io/util-profile"
TOPOLOGY_ANNOTATIONS = {
    "kueue.x-k8s.io/podset-required-topology",
    "kueue.x-k8s.io/podset-preferred-topology",
}
TOPOLOGY_LEVELS = {
    "topology.kubernetes.io/zone", "kube-sim.io/spine",
    "topology.kubernetes.io/rack", "kubernetes.io/hostname",
}
GPU_RESOURCES = get_args(WorkloadGpuResource)
TOLERATIONS = (
    {"key": "kwok.x-k8s.io/node", "operator": "Exists", "effect": "NoSchedule"},
    {"key": "nvidia.com/gpu", "operator": "Exists", "effect": "NoSchedule"},
)
NATIVE_PATH = f"/apis/{NATIVE_API}/namespaces/{WORKLOAD_NAMESPACE}"
COLLECTIONS = {
    kind: (version, path) for path, version, kind in
    (RESOURCES[key] for key in ("jobs", "jobsets", "deployments", "podgroups"))
} | {"Workload": (NATIVE_API, f"{NATIVE_PATH}/workloads")}
CONTROLLERS = {"Job", "JobSet", "Deployment"}
logger = logging.getLogger(__name__)


def _job(template: dict[str, Any], replicas: int, *, indexed: bool, kueue: bool) -> dict[str, Any]:
    return {
        "parallelism": replicas,
        # Match the seeder's TAS indexing without triggering an automatic native gang.
        "completions": replicas + int(kueue),
        "completionMode": "Indexed" if indexed else "NonIndexed",
        "template": deepcopy(template),
    }


def _form_manifests(
    form: WorkloadForm, strategy: SchedulingStrategyId, scoring: ScoringProfileId,
) -> list[dict[str, Any]]:
    service = form.kind == "Deployment"
    training = not service and bool(form.gpuResource or form.kind == "JobSet")
    queued = strategy == "kueue" and not service
    gang = not service and (form.kind == "JobSet" or form.replicas > 1)
    native = strategy == "k8s-native" and gang
    if form.kind == "JobSet" and strategy != "kueue":
        raise ValueError("JobSet requires the Kueue strategy")

    labels = {
        WORKLOAD_LABEL: form.name, TYPE_LABEL: (
            "inference-realtime" if service else "pretraining" if training else "cpu-preprocess"
        ),
        PRIORITY_LABEL: "normal", MANAGED_LABEL: "true", STRATEGY_LABEL: strategy,
    }
    if gang:
        labels["kube-sim.io/gang-id"] = form.name
        labels["kube-sim.io/gang-size"] = str(form.replicas + (form.kind == "JobSet"))
    if queued:
        labels[QUEUE_LABEL] = "lq-training" if training else "lq-inference"

    annotations = {PROFILE_ANNOTATION: "bursty-inference" if service else "compute-bound" if training else "cpu-etl"}
    if queued:
        annotations["kueue.x-k8s.io/podset-preferred-topology"] = "kubernetes.io/hostname"
    resources = {"cpu": "2", "memory": "4Gi"}
    if form.gpuResource:
        resources[form.gpuResource] = str(form.gpusPerReplica)
    template = {
        "metadata": {"labels": labels.copy(), "annotations": annotations},
        "spec": {
            "schedulerName": "binpack-scheduler" if scoring == "binpack" else "default-scheduler",
            "restartPolicy": "Always" if service else "Never",
            "priorityClassName": "kube-sim-normal",
            "automountServiceAccountToken": False,
            "terminationGracePeriodSeconds": 0,
            "tolerations": [dict(entry) for entry in TOLERATIONS[:2 if form.gpuResource else 1]],
            "containers": [{
                "name": "workload", "image": PAUSE_IMAGE,
                "resources": {"requests": resources, "limits": resources.copy()},
            }],
        },
    }

    def manifest(kind: str, name: str, spec: dict[str, Any]) -> dict[str, Any]:
        return {
            "apiVersion": COLLECTIONS[kind][0], "kind": kind,
            "metadata": {"name": name, "namespace": WORKLOAD_NAMESPACE, "labels": labels.copy()},
            "spec": spec,
        }

    if service:
        return [manifest("Deployment", form.name, {
            "replicas": form.replicas, "selector": {"matchLabels": {WORKLOAD_LABEL: form.name}},
            "template": template,
        })]
    if form.kind == "JobSet":
        return [manifest("JobSet", form.name, {
            "suspend": True,
            "replicatedJobs": [
                {"name": role, "replicas": 1, "template": {
                    "spec": _job(template, count, indexed=True, kueue=True),
                }}
                for role, count in (("leader", 1), ("workers", form.replicas))
            ],
        })]
    if native:
        group = f"{form.name}-workers"
        policy = {"gang": {"minCount": form.replicas}}
        template["spec"]["schedulingGroup"] = {"podGroupName": group}
        return [
            manifest("Workload", form.name, {
                "podGroupTemplates": [{"name": "workers", "schedulingPolicy": deepcopy(policy)}],
            }),
            manifest("PodGroup", group, {
                "podGroupTemplateRef": {"workload": {
                    "workloadName": form.name, "podGroupTemplateName": "workers",
                }},
                "schedulingPolicy": policy,
            }),
            manifest("Job", form.name, _job(template, form.replicas, indexed=True, kueue=False)),
        ]
    spec = _job(template, form.replicas, indexed=queued, kueue=queued)
    if queued:
        spec["suspend"] = True
    return [manifest("Job", form.name, spec)]


class _DraftLoader(yaml.SafeLoader):
    def compose_node(self, parent: Any, index: Any) -> yaml.Node:
        if self.check_event(AliasEvent):
            raise yaml.YAMLError("YAML aliases are unsupported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        result = super().construct_mapping(node, deep=deep)
        if len(result) != len(node.value):
            raise yaml.YAMLError("Duplicate YAML mapping keys")
        return result


def _mapping(value: Any, path: str, only: set[str] | None = None) -> dict[str, Any]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ValueError(f"{path} must be a mapping")
    unexpected = value.keys() - only if only is not None else set()
    if unexpected:
        raise ValueError(f"Unsupported {path} field: {min(unexpected)}")
    return value


def _metadata(meta: Any, expected: dict[str, Any], path: str) -> dict[str, Any]:
    meta = _mapping(meta, path, {"labels", "annotations"} | expected.keys())
    for key in expected.keys() - {"labels", "annotations"}:
        if meta.get(key, expected[key]) != expected[key]:
            raise ValueError(f"{path}.{key} must be {expected[key]}")
    result = {**expected, **meta}
    for key in ("labels", "annotations"):
        custom = _mapping(meta.get(key, {}), f"{path}.{key}")
        defaults = expected.get(key, {})
        for name, value in custom.items():
            reserved = name.startswith(("kube-sim.io/", "kwok.x-k8s.io/", "kueue.x-k8s.io/",
                                        "jobset.sigs.k8s.io/", "jobset.x-k8s.io/"))
            editable_topology = (
                key == "annotations" and name in TOPOLOGY_ANNOTATIONS and
                TOPOLOGY_ANNOTATIONS.intersection(defaults) and value in TOPOLOGY_LEVELS
                if isinstance(value, str) else False
            )
            if not isinstance(value, str) or (reserved and defaults.get(name) != value and not editable_topology):
                raise ValueError(f"Unsupported {path}.{key} entry: {name}")
        if key in meta or key in expected:
            if TOPOLOGY_ANNOTATIONS.intersection(custom):
                defaults = {name: value for name, value in defaults.items() if name not in TOPOLOGY_ANNOTATIONS}
            result[key] = {**defaults, **custom}
    return result


def _pod_template(template: Any, expected: dict[str, Any]) -> dict[str, Any]:
    template = _mapping(template, "pod template", {"metadata", "spec"})
    expected_spec = expected["spec"]
    spec = _mapping(template.get("spec"), "pod spec", set(expected_spec) | {"nodeSelector"})
    fixed_fields = expected_spec.keys() - {"containers", "priorityClassName"}
    for key in fixed_fields:
        if spec.get(key, expected_spec[key]) != expected_spec[key]:
            raise ValueError(f"Unsupported pod spec value for {key}")
    if spec.get("priorityClassName", "kube-sim-normal") not in {
        "kube-sim-normal", "kube-sim-high", "kube-sim-critical", "kube-sim-spot",
    }:
        raise ValueError("Choose a kube-sim priority class")
    if "nodeSelector" in spec and not all(
        isinstance(value, str) for value in _mapping(spec["nodeSelector"], "nodeSelector").values()
    ):
        raise ValueError("nodeSelector values must be strings")

    containers = spec.get("containers")
    if not isinstance(containers, list) or len(containers) != 1:
        raise ValueError("A simulator pod needs exactly one pause container")
    container = _mapping(containers[0], "container", {"name", "image", "resources"})
    if container.get("image") != PAUSE_IMAGE:
        raise ValueError(f"The simulator container image must be {PAUSE_IMAGE}")
    resources = _mapping(container.get("resources"), "resources", {"requests", "limits"})
    normalized_resources = {}
    for field in ("requests", "limits"):
        quantities = _mapping(resources.get(field, {}), f"resources.{field}", {"cpu", "memory", *GPU_RESOURCES})
        if not all(type(value) in (int, str) for value in quantities.values()):
            raise ValueError("Resource quantities must be integers or Kubernetes quantity strings")
        if field in resources:
            normalized_resources[field] = {key: str(value) for key, value in quantities.items()}
    return {
        "metadata": _metadata(template.get("metadata", {}), expected["metadata"], "pod metadata"),
        "spec": {
            **expected_spec, **spec,
            "containers": [{**container, "resources": normalized_resources}],
        },
    }


def _form_from_draft(root: dict[str, Any]) -> WorkloadForm:
    spec = root["spec"]
    kind = root["kind"]
    if kind == "JobSet":
        jobs = {entry["name"]: entry["template"]["spec"] for entry in spec["replicatedJobs"]}
        spec = jobs["workers"]
    replicas = spec["replicas"] if kind == "Deployment" else spec["parallelism"]
    resources = spec["template"]["spec"]["containers"][0]["resources"]
    requests = {**resources.get("limits", {}), **resources.get("requests", {})}
    gpus = requests.keys() & set(GPU_RESOURCES)
    if len(gpus) > 1:
        raise ValueError("Choose one GPU resource per replica")
    gpu = next(iter(gpus), None)
    return WorkloadForm(
        kind=kind, name=root["metadata"]["name"], replicas=replicas,
        gpuResource=gpu, gpusPerReplica=requests[gpu] if gpu else 0,
    )


def _draft_manifests(
    contents: str, strategy: SchedulingStrategyId, scoring: ScoringProfileId,
) -> tuple[list[dict[str, Any]], WorkloadForm | None]:
    try:
        docs = [doc for doc in yaml.load_all(contents, Loader=_DraftLoader) if doc is not None]
    except (yaml.YAMLError, RecursionError) as exc:
        raise ValueError(f"Invalid workload YAML: {exc}") from exc
    by_kind = {}
    for doc in docs:
        doc = _mapping(doc, "manifest", {"apiVersion", "kind", "metadata", "spec"})
        kind = doc.get("kind")
        if not isinstance(kind, str) or kind not in COLLECTIONS or doc.get("apiVersion") != COLLECTIONS[kind][0]:
            raise ValueError("Use a Job, Deployment, JobSet, or its native gang resources")
        if kind in by_kind:
            raise ValueError(f"Only one {kind} document is supported")
        by_kind[kind] = doc
    controllers = by_kind.keys() & CONTROLLERS
    if len(controllers) != 1:
        raise ValueError("Include exactly one Job, Deployment, or JobSet")
    try:
        form = _form_from_draft(by_kind[next(iter(controllers))])
    except ValidationError:
        raise
    except (AttributeError, IndexError, KeyError, TypeError) as exc:
        raise ValueError("Include a controller name, replica count, and pod template with resources") from exc
    expected = _form_manifests(form, strategy, scoring)
    if by_kind.keys() != {doc["kind"] for doc in expected}:
        raise ValueError("The YAML documents must match the active strategy and replica count")
    changed = []
    for baseline in expected:
        current = by_kind[baseline["kind"]]
        metadata = _metadata(current.get("metadata"), baseline["metadata"], "metadata")
        spec = _mapping(current.get("spec"), "controller spec", set(baseline["spec"]))
        target = {**baseline["spec"]}
        if "template" in target:
            target["template"] = _pod_template(spec.get("template"), target["template"])
        if "replicatedJobs" in target:
            roles = spec.get("replicatedJobs")
            if not isinstance(roles, list) or len(roles) != 2:
                raise ValueError("A JobSet requires one leader and one worker group")
            for role, reference in zip(roles, target["replicatedJobs"]):
                role = _mapping(role, "replicated job", {"name", "replicas", "template"})
                job = _mapping(role.get("template"), "replicated job template", {"spec"}).get("spec")
                job = _mapping(job, "replicated job spec", set(reference["template"]["spec"]))
                template = _pod_template(job.get("template"), reference["template"]["spec"]["template"])
                if {**role, "template": {"spec": {**job, "template": reference["template"]["spec"]["template"]}}} != reference:
                    raise ValueError("JobSet YAML must use one leader and match the worker count")
                reference["template"]["spec"]["template"] = template
        for key in target.keys() - {"template", "replicatedJobs"}:
            if spec.get(key, target[key]) != target[key]:
                raise ValueError(f"Unsupported controller spec value for {key}")
        changed.append({**baseline, "metadata": metadata, "spec": target})
    canonical = _form_manifests(form, strategy, scoring)
    return changed, form if changed == canonical else None


def build_workload(
    request: WorkloadCreateRequest, strategy: SchedulingStrategyId, scoring: ScoringProfileId,
) -> tuple[list[dict[str, Any]], WorkloadForm | None]:
    if request.form is not None:
        return _form_manifests(request.form, strategy, scoring), request.form
    return _draft_manifests(request.yaml or "", strategy, scoring)


def preview_workload(
    request: WorkloadCreateRequest, strategy: SchedulingStrategyId, scoring: ScoringProfileId,
) -> WorkloadPreview:
    manifests, form = build_workload(request, strategy, scoring)
    return WorkloadPreview(yaml=yaml.safe_dump_all(manifests, sort_keys=False), form=form)


async def create_workload(client: AsyncK8sClient, manifests: list[dict[str, Any]]) -> str:
    name = manifests[-1]["metadata"]["name"]
    requests = [(COLLECTIONS[manifest["kind"]][1], manifest) for manifest in manifests]
    created = []
    try:
        for path, manifest in requests:
            # Native admission validates each child's references to already-existing parents.
            await client.request("POST", path, body=manifest, params={"dryRun": "All", "fieldValidation": "Strict"})
            resource = await client.request("POST", path, body=manifest, params={"fieldValidation": "Strict"})
            created.append((path, resource))
        if len(created) == 3:
            uid = created[-1][1]["metadata"]["uid"]
            owner = {"apiVersion": "batch/v1", "kind": "Job", "name": name, "uid": uid,
                     "controller": True, "blockOwnerDeletion": True}
            for path, resource in created[:-1]:
                await client.request(
                    "PATCH", f"{path}/{resource['metadata']['name']}",
                    body={"metadata": {"ownerReferences": [owner]}}, merge_patch=True,
                )
    except (Exception, asyncio.CancelledError):
        for path, resource in reversed(created):
            try:
                await delete_resource(client, path, resource, propagation_policy="Background")
            except Exception:
                logger.exception("Failed to roll back newly created workload resource")
        raise
    return name
