"""Portable simulator-owned Kubernetes resources for scenario save and restore."""

from __future__ import annotations

import math
import re
from typing import Any

from fastapi import HTTPException

from app.config import VALID_PRESET_IDS, WORKLOAD_NAMESPACE
from app.k8s_parser import parse_k8s_node, parse_k8s_pod
from app.schemas import ScenarioFile

_RESOURCE_NAME = re.compile(
    r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?(?:\.[a-z0-9](?:[-a-z0-9]*[a-z0-9])?)*"
)
_PAUSE_IMAGES = {"registry.k8s.io/pause:3.9", "registry.k8s.io/pause:3.10"}


def is_simulator_node(node: dict[str, Any]) -> bool:
    annotations = (node.get("metadata") or {}).get("annotations") or {}
    return annotations.get("kwok.x-k8s.io/node") == "fake"


def is_simulator_pod(pod: dict[str, Any]) -> bool:
    meta = pod.get("metadata") or {}
    return meta.get("namespace") == WORKLOAD_NAMESPACE and bool(
        (meta.get("labels") or {}).get("kube-sim.io/workload-id")
    )


def _resource_metadata(raw: dict[str, Any], kind: str) -> dict[str, Any]:
    if raw.get("kind") != kind or raw.get("apiVersion") != "v1":
        raise ValueError(f"Expected a v1 {kind}")
    meta = raw["metadata"]
    name = meta.get("name")
    if not isinstance(name, str) or len(name) > 253 or not _RESOURCE_NAME.fullmatch(name):
        raise ValueError(f"Invalid {kind.lower()} name")

    labels = meta.get("labels") or {}
    annotations = meta.get("annotations") or {}
    if not all(isinstance(value, str) for value in (*labels.values(), *annotations.values())):
        raise ValueError(f"Invalid labels or annotations for {name}")
    return {
        "name": name,
        "labels": dict(labels),
        "annotations": {
            key: value for key, value in annotations.items() if key.startswith("kube-sim.io/")
        },
    }


def _fields(raw: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    return {name: raw[name] for name in names if name in raw}


def _normalize_node(raw: dict[str, Any]) -> dict[str, Any]:
    meta = _resource_metadata(raw, "Node")
    if not is_simulator_node(raw):
        raise ValueError(f"Node {meta['name']} is missing the KWOK fake node annotation")
    meta["annotations"]["kwok.x-k8s.io/node"] = "fake"
    meta["labels"]["kube-sim.io/managed"] = "true"

    status = raw["status"]
    node = {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": meta,
        "spec": _fields(raw.get("spec") or {}, ("taints", "unschedulable")),
        "status": {
            **_fields(status, ("capacity", "allocatable")),
            "conditions": [
                _fields(cond, ("type", "status"))
                for cond in status.get("conditions", [])
                if cond.get("type") == "Ready"
            ],
        },
    }
    for inventory in ("capacity", "allocatable"):
        if inventory in status and not isinstance(status[inventory], dict):
            raise ValueError(f"Invalid {inventory} for {meta['name']}")
    parsed = parse_k8s_node(node)
    if (
        not all(math.isfinite(n) and n >= 0 for n in (
            parsed.cpu_capacity_cores, parsed.ram_capacity_mib, parsed.hourly_cost_usd,
        ))
        or not 0 <= parsed.physical_gpu_count <= 8
        or not 1 <= parsed.time_slice_replicas <= 4
        or sum(parsed.allocatable_mig_counts.values()) > 56
    ):
        raise ValueError(f"Invalid simulated hardware capacity for {meta['name']}")
    if parsed.mig_layout is not None and (
        len(parsed.mig_layout) > parsed.physical_gpu_count
        or any(
            not 0 <= int(gpu["gpu"]) < parsed.physical_gpu_count
            or not isinstance(gpu["slices"], list)
            or len(gpu["slices"]) > 7
            or any(not re.fullmatch(r"[1-7]g\.[0-9]{1,2}gb", s) for s in gpu["slices"])
            for gpu in parsed.mig_layout
        )
    ):
        raise ValueError(f"Invalid MIG layout for {meta['name']}")
    return node


def _normalize_pod(raw: dict[str, Any]) -> dict[str, Any]:
    meta = _resource_metadata(raw, "Pod")
    if not is_simulator_pod(raw):
        raise ValueError(f"Pod {meta['name']} is outside the simulator workload scope")
    meta["namespace"] = WORKLOAD_NAMESPACE
    creation_time = raw["metadata"].get("creationTimestamp")
    if isinstance(creation_time, str):
        meta["creationTimestamp"] = creation_time

    spec = raw["spec"]
    containers = spec["containers"]
    if not containers or any(container.get("image") not in _PAUSE_IMAGES for container in containers):
        raise ValueError(f"Pod {meta['name']} must use a simulator pause image")

    # Rebuild the scheduling inputs. Never carry executable options, volumes,
    # security contexts, credentials, or controller annotations into a restore.
    pod_spec = _fields(spec, ("affinity", "nodeName", "schedulingGates", "tolerations"))
    pod_spec["nodeSelector"] = {
        **(spec.get("nodeSelector") or {}),
        "kube-sim.io/managed": "true",
    }
    pod_spec["automountServiceAccountToken"] = False
    pod_spec["enableServiceLinks"] = False
    pod_spec["terminationGracePeriodSeconds"] = 0
    pod_spec["containers"] = [
        {
            "name": container["name"],
            "image": container["image"],
            "resources": _fields(container.get("resources") or {}, ("requests", "limits")),
        }
        for container in containers
    ]

    status = raw.get("status") or {}
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": meta,
        "spec": pod_spec,
        "status": {
            "phase": status.get("phase", "Pending"),
            "conditions": [
                _fields(cond, ("type", "status", "reason", "message"))
                for cond in status.get("conditions", [])
                if cond.get("type") == "PodScheduled"
            ],
        },
    }
    parsed = parse_k8s_pod(pod)
    if parsed is None or (
        not all(math.isfinite(n) and n >= 0 for n in (parsed.cpu_cores, parsed.ram_mib))
        or not isinstance(parsed.scheduler_message, (str, type(None)))
        or any(not isinstance(toleration, dict) for toleration in parsed.tolerations)
    ):
        raise ValueError(f"Invalid simulated workload pod {meta['name']}")
    return pod


def validate_scenario_file(
    saved: ScenarioFile,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Validate and normalize saved resources before changing the active cluster."""
    try:
        if saved.activePreset is not None and saved.activePreset not in VALID_PRESET_IDS:
            raise ValueError("Unknown preset in scenario file")
        nodes = [_normalize_node(node) for node in saved.nodes]
        pods = [_normalize_pod(pod) for pod in saved.pods]
        nodes_by_name = {node["metadata"]["name"]: node for node in nodes}
        pods_by_name = {pod["metadata"]["name"]: pod for pod in pods}
        if len(nodes_by_name) != len(nodes) or len(pods_by_name) != len(pods):
            raise ValueError("Scenario contains duplicate resource names")
        for pod in pods:
            assigned_node = pod["spec"].get("nodeName")
            if assigned_node is not None and assigned_node not in nodes_by_name:
                raise ValueError(f"Pod {pod['metadata']['name']} refers to a missing node")
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as exc:
        detail = str(exc) if isinstance(exc, ValueError) else "Invalid resource in scenario file"
        raise HTTPException(status_code=422, detail=detail) from exc
    return nodes_by_name, pods_by_name


def build_scenario_file(
    active_preset: str | None,
    raw_nodes: list[dict[str, Any]],
    raw_pods: list[dict[str, Any]],
) -> ScenarioFile:
    nodes = [
        _normalize_node({"apiVersion": "v1", "kind": "Node", **node})
        for node in raw_nodes if is_simulator_node(node)
    ]
    node_names = {node["metadata"]["name"] for node in nodes}
    node_names.add("")
    pods = [
        _normalize_pod({"apiVersion": "v1", "kind": "Pod", **pod})
        for pod in raw_pods
        if is_simulator_pod(pod)
        and not pod["metadata"].get("deletionTimestamp")
        and (pod.get("status") or {}).get("phase") not in {"Failed", "Succeeded"}
        and ((pod.get("spec") or {}).get("nodeName") or "") in node_names
    ]
    return ScenarioFile(version=1, mode="live", activePreset=active_preset, nodes=nodes, pods=pods)
