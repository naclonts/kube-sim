"""Raw K8s manifest -> YAML rendering for the UI's YAML inspector."""

from __future__ import annotations

import copy
from typing import Any

import yaml

from app.schemas import WorkloadItem, YamlManifestResponse

_HIGHLIGHT_PATHS = [
    "metadata.labels",
    "metadata.annotations",
    "spec.taints",
    "spec.schedulingGates",
    "spec.nodeSelector",
    "spec.affinity",
    "spec.tolerations",
    "spec.containers",
    "status.allocatable",
    "status.conditions",
]


def _sanitize(raw: dict[str, Any], kind: str, include_managed_fields: bool) -> dict[str, Any]:
    obj = copy.deepcopy(raw)
    if not include_managed_fields:
        (obj.get("metadata") or {}).pop("managedFields", None)
    # apiVersion/kind first, remaining keys keep their order.
    ordered: dict[str, Any] = {"apiVersion": obj.pop("apiVersion", "v1"), "kind": obj.pop("kind", kind)}
    ordered.update(obj)
    return ordered


def _get_path(doc: dict[str, Any], path: str) -> Any:
    cur: Any = doc
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _highlights(docs: list[dict[str, Any]], extra: list[str] | None = None) -> list[str]:
    paths = _HIGHLIGHT_PATHS + (extra or [])
    return [p for p in paths if any(_get_path(d, p) for d in docs)]


def _dump(doc: dict[str, Any]) -> str:
    return yaml.safe_dump(doc, sort_keys=False, width=100)


def render_node(raw: dict[str, Any], include_managed_fields: bool) -> YamlManifestResponse:
    doc = _sanitize(raw, "Node", include_managed_fields)
    return YamlManifestResponse(
        kind="Node",
        name=doc.get("metadata", {}).get("name", ""),
        namespace=None,
        yaml=_dump(doc),
        highlights=_highlights([doc]),
    )


def render_pod(raw: dict[str, Any], include_managed_fields: bool) -> YamlManifestResponse:
    doc = _sanitize(raw, "Pod", include_managed_fields)
    meta = doc.get("metadata", {})
    return YamlManifestResponse(
        kind="Pod",
        name=meta.get("name", ""),
        namespace=meta.get("namespace"),
        yaml=_dump(doc),
        highlights=_highlights([doc]),
    )


def render_workload(
    wl: WorkloadItem, raw_pods: list[dict[str, Any]], include_managed_fields: bool
) -> YamlManifestResponse:
    pods = sorted(
        (_sanitize(p, "Pod", include_managed_fields) for p in raw_pods),
        key=lambda d: d.get("metadata", {}).get("name", ""),
    )
    rep = pods[0] if pods else {}
    rep_meta = rep.get("metadata", {})
    namespace = rep_meta.get("namespace")
    wl_doc: dict[str, Any] = {
        "apiVersion": "kube-sim.io/v1alpha1",
        "kind": "Workload",
        "metadata": {
            "name": wl.workloadId,
            "namespace": namespace,
            "labels": rep_meta.get("labels") or {},
            "annotations": rep_meta.get("annotations") or {},
        },
        "spec": {
            "replicas": wl.totalPods,
            "gangScheduling": {
                "enabled": wl.isGang,
                "gangId": wl.gangId,
                "minAvailable": wl.totalPods if wl.isGang else 1,
            },
            "template": {
                "metadata": {
                    "labels": rep_meta.get("labels") or {},
                    "annotations": rep_meta.get("annotations") or {},
                },
                "spec": rep.get("spec") or {},
            },
        },
        "status": {
            "phase": wl.phase,
            "desiredPods": wl.totalPods,
            "runningPods": wl.runningPods,
            "pendingPods": wl.pendingPods,
            "unschedulablePods": wl.unschedulablePods,
            "failureCategory": wl.failureCategory,
            "schedulerMessage": wl.schedulerMessage,
        },
    }
    docs = [wl_doc, *pods]
    return YamlManifestResponse(
        kind="Workload",
        name=wl.workloadId,
        namespace=namespace,
        yaml="---\n".join(_dump(d) for d in docs),
        highlights=_highlights(docs, extra=["spec.gangScheduling", "status"]),
    )
