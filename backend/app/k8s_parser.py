"""Kubernetes Node and Pod parsers with exact quantity and label/annotation handling."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.schemas import GpuMode, WorkloadPhase

_CPU_SUFFIX_FACTORS: dict[str, float] = {
    "n": 1e-9,
    "u": 1e-6,
    "m": 1e-3,
    "": 1.0,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
}

_MEM_MIB_FACTORS: dict[str, float] = {
    "": 1.0 / (1024.0 * 1024.0),
    "Ki": 1.0 / 1024.0,
    "Mi": 1.0,
    "Gi": 1024.0,
    "Ti": 1024.0 * 1024.0,
    "Pi": 1024.0 * 1024.0 * 1024.0,
    "k": 1e3 / (1024.0 * 1024.0),
    "K": 1e3 / (1024.0 * 1024.0),
    "M": 1e6 / (1024.0 * 1024.0),
    "G": 1e9 / (1024.0 * 1024.0),
    "T": 1e12 / (1024.0 * 1024.0),
}

_QTY_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([A-Za-z]*)\s*$")
_MIG_RE = re.compile(r"^(\d+)g\.(\d+)gb$", re.IGNORECASE)

POOL_TO_GPU_PRODUCT: dict[str, str] = {
    "h100-whole": "NVIDIA-H100-80GB",
    "a100-whole": "NVIDIA-A100-80GB",
    "a100-mig": "NVIDIA-A100-80GB",
    "l40s-whole": "NVIDIA-L40S-48GB",
    "l4-shared": "NVIDIA-L4-24GB",
    "cpu-standard": "NONE",
}

DEFAULT_SKU_VRAM_MIB: dict[str, int] = {
    "NVIDIA-H100-80GB": 81920,
    "NVIDIA-A100-80GB": 81920,
    "NVIDIA-L40S-48GB": 49152,
    "NVIDIA-L4-24GB": 24576,
    "NONE": 0,
}


def parse_cpu_cores(raw: Any) -> float:
    """Parse a Kubernetes CPU quantity string or number into float vCPU cores."""
    if raw is None:
        return 0.0
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).strip()
    if not s:
        return 0.0
    m = _QTY_RE.match(s)
    if not m:
        try:
            return float(s)
        except ValueError:
            return 0.0
    num_str, suffix = m.groups()
    factor = _CPU_SUFFIX_FACTORS.get(suffix, 1.0)
    return float(num_str) * factor


def parse_memory_mib(raw: Any) -> float:
    """Parse a Kubernetes memory quantity string or number into float MiB."""
    if raw is None:
        return 0.0
    if isinstance(raw, (int, float)):
        return float(raw) / (1024.0 * 1024.0)
    s = str(raw).strip()
    if not s:
        return 0.0
    m = _QTY_RE.match(s)
    if not m:
        try:
            return float(s) / (1024.0 * 1024.0)
        except ValueError:
            return 0.0
    num_str, suffix = m.groups()
    factor = _MEM_MIB_FACTORS.get(suffix, 1.0 / (1024.0 * 1024.0))
    return float(num_str) * factor


def parse_mig_profile_spec(profile: str) -> tuple[float, int]:
    """Return (gpuEquivalent, vramCapacityMiB) for a MIG slice profile like '3g.40gb'."""
    m = _MIG_RE.match(profile.strip())
    if not m:
        return (0.1429, 10240)
    compute_slices = int(m.group(1))
    vram_gb = int(m.group(2))
    gpu_equiv = 1.0 if compute_slices >= 7 else round(compute_slices / 7.0, 4)
    return (gpu_equiv, vram_gb * 1024)


def parse_timestamp_ms(iso_str: str | None) -> int:
    """Parse RFC3339 Kubernetes timestamp into epoch milliseconds."""
    if not iso_str:
        return 0
    try:
        normalized = iso_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    except ValueError:
        return 0


@dataclass(slots=True)
class ParsedNode:
    name: str
    spine: str
    rack: str
    zone: str
    node_pool: str
    network_tier: str
    gpu_product: str
    gpu_mode: GpuMode
    mig_strategy: str
    physical_gpu_count: int
    gpu_memory_mib: int
    nvlink_domain_size: int
    hourly_cost_usd: float
    ready: bool
    cpu_capacity_cores: float
    ram_capacity_mib: float
    mig_layout: list[dict[str, Any]] | None
    time_slice_replicas: int
    allocatable_mig_counts: dict[str, int]
    allocatable_shared_gpus: int
    labels: dict[str, str]
    taints: list[dict[str, str]] = field(default_factory=list)


@dataclass(slots=True)
class ParsedPod:
    name: str
    namespace: str
    workload_id: str
    workload_type: str
    priority_class: str
    util_profile: str
    phase: WorkloadPhase
    node_name: str | None
    scheduler_message: str | None
    is_scheduling_gated: bool
    gang_id: str | None
    gang_size: int | None
    cpu_cores: float
    ram_mib: float
    gpu_resource_name: str
    gpu_request: int
    gpu_indices: list[int]
    nvlink_contiguous: bool
    target_gpu_sku: str | None
    required_spine: str | None
    required_rack: str | None
    required_node_pool: str | None
    required_rack_topology: bool
    created_at_epoch_ms: int
    tolerations: list[dict[str, Any]] = field(default_factory=list)
    pod_group_name: str | None = None
    required_topology: str | None = None
    preempted: bool = False
    virtual: bool = False


def parse_k8s_node(raw: dict[str, Any]) -> ParsedNode:
    """Convert a raw Kubernetes Node dict into a normalized ParsedNode."""
    meta = raw.get("metadata") or {}
    spec = raw.get("spec") or {}
    status = raw.get("status") or {}

    name = str(meta.get("name") or "unknown-node")
    labels: dict[str, str] = {str(k): str(v) for k, v in (meta.get("labels") or {}).items()}
    annotations: dict[str, str] = {
        str(k): str(v) for k, v in (meta.get("annotations") or {}).items()
    }

    allocatable = status.get("allocatable") or status.get("capacity") or {}
    capacity = status.get("capacity") or allocatable

    spine = labels.get("kube-sim.io/spine", "spine-00")
    rack = labels.get("topology.kubernetes.io/rack", "rack-s00-r00")
    zone = labels.get("topology.kubernetes.io/zone", "us-sim-1a")
    node_pool = labels.get("kube-sim.io/node-pool", "cpu-standard")
    network_tier = labels.get("kube-sim.io/network-tier", "eth-100g")

    gpu_product = labels.get("nvidia.com/gpu.product") or POOL_TO_GPU_PRODUCT.get(
        node_pool, "NONE"
    )

    alloc_mig: dict[str, int] = {}
    for k, v in allocatable.items():
        if k.startswith("nvidia.com/mig-"):
            prof = k.removeprefix("nvidia.com/mig-")
            try:
                cnt = int(float(str(v)))
            except ValueError:
                cnt = 0
            if cnt > 0:
                alloc_mig[prof] = cnt

    try:
        alloc_whole = int(float(str(allocatable.get("nvidia.com/gpu", 0))))
    except ValueError:
        alloc_whole = 0

    try:
        alloc_shared = int(float(str(allocatable.get("nvidia.com/gpu.shared", 0))))
    except ValueError:
        alloc_shared = 0

    raw_mode = labels.get("kube-sim.io/gpu-mode", "").strip().lower()
    if raw_mode in {"whole", "mig", "time-sliced", "none"}:
        gpu_mode: GpuMode = raw_mode  # type: ignore[assignment]
    elif alloc_mig:
        gpu_mode = "mig"
    elif alloc_shared > 0:
        gpu_mode = "time-sliced"
    elif alloc_whole > 0:
        gpu_mode = "whole"
    else:
        gpu_mode = "none"

    mig_strategy = labels.get("nvidia.com/mig.strategy", "none")

    try:
        physical_gpu_count = int(labels.get("nvidia.com/gpu.count", str(alloc_whole)))
    except ValueError:
        physical_gpu_count = alloc_whole

    if gpu_mode == "none" or gpu_product == "NONE":
        physical_gpu_count = 0
        gpu_mode = "none"

    try:
        gpu_memory_mib = int(
            labels.get("nvidia.com/gpu.memory", str(DEFAULT_SKU_VRAM_MIB.get(gpu_product, 0)))
        )
    except ValueError:
        gpu_memory_mib = DEFAULT_SKU_VRAM_MIB.get(gpu_product, 0)
    if gpu_memory_mib == 0 and physical_gpu_count > 0:
        gpu_memory_mib = DEFAULT_SKU_VRAM_MIB.get(gpu_product, 81920)

    try:
        nvlink_domain_size = int(
            labels.get(
                "kube-sim.io/nvlink-domain-size",
                str(physical_gpu_count if gpu_mode == "whole" else (1 if physical_gpu_count else 0)),
            )
        )
    except ValueError:
        nvlink_domain_size = 1 if physical_gpu_count > 0 else 0

    try:
        hourly_cost_usd = float(labels.get("kube-sim.io/hourly-cost-usd", "0.0"))
    except ValueError:
        hourly_cost_usd = 0.0

    conditions = status.get("conditions") or []
    ready_cond = next((c for c in conditions if c.get("type") == "Ready"), None)
    if ready_cond is not None:
        ready = str(ready_cond.get("status", "")).lower() == "true"
    else:
        ready = bool(allocatable)

    cpu_capacity_cores = parse_cpu_cores(allocatable.get("cpu") or capacity.get("cpu") or 0)
    ram_capacity_mib = parse_memory_mib(allocatable.get("memory") or capacity.get("memory") or 0)

    mig_layout: list[dict[str, Any]] | None = None
    raw_mig_layout = annotations.get("kube-sim.io/mig-layout")
    if raw_mig_layout:
        try:
            parsed_json = json.loads(raw_mig_layout)
            if isinstance(parsed_json, list):
                mig_layout = parsed_json
        except json.JSONDecodeError:
            mig_layout = None

    try:
        time_slice_replicas = int(annotations.get("kube-sim.io/time-slice-replicas", "0"))
    except ValueError:
        time_slice_replicas = 0
    if time_slice_replicas <= 0:
        if gpu_mode == "time-sliced" and physical_gpu_count > 0 and alloc_shared > 0:
            time_slice_replicas = max(1, alloc_shared // physical_gpu_count)
        else:
            time_slice_replicas = 4

    taints = [
        {
            "key": str(t.get("key", "")),
            "value": str(t.get("value", "")),
            "effect": str(t.get("effect", "")),
        }
        for t in (spec.get("taints") or [])
        if t.get("effect") in {"NoSchedule", "NoExecute"}
        and not str(t.get("key", "")).startswith("kwok.x-k8s.io/")
    ]

    return ParsedNode(
        name=name,
        spine=spine,
        rack=rack,
        zone=zone,
        node_pool=node_pool,
        network_tier=network_tier,
        gpu_product=gpu_product,
        gpu_mode=gpu_mode,
        mig_strategy=mig_strategy,
        physical_gpu_count=physical_gpu_count,
        gpu_memory_mib=gpu_memory_mib,
        nvlink_domain_size=nvlink_domain_size,
        hourly_cost_usd=hourly_cost_usd,
        ready=ready,
        cpu_capacity_cores=cpu_capacity_cores,
        ram_capacity_mib=ram_capacity_mib,
        mig_layout=mig_layout,
        time_slice_replicas=time_slice_replicas,
        allocatable_mig_counts=alloc_mig,
        allocatable_shared_gpus=alloc_shared,
        labels=labels,
        taints=taints,
    )


def _extract_node_affinity_selectors(affinity: dict[str, Any]) -> dict[str, str]:
    """Extract simple single-value In/Equals nodeAffinity matchExpressions."""
    result: dict[str, str] = {}
    node_aff = affinity.get("nodeAffinity") or {}
    req = node_aff.get("requiredDuringSchedulingIgnoredDuringExecution") or {}
    terms = req.get("nodeSelectorTerms") or []
    if len(terms) == 1:
        for expr in terms[0].get("matchExpressions") or []:
            op = expr.get("operator")
            vals = expr.get("values") or []
            key = expr.get("key")
            if op == "In" and len(vals) == 1 and key:
                result[str(key)] = str(vals[0])
    return result


def _has_rack_pod_affinity(affinity: dict[str, Any]) -> bool:
    """Detect required podAffinity constrained to topology.kubernetes.io/rack."""
    pod_aff = affinity.get("podAffinity") or {}
    req_list = pod_aff.get("requiredDuringSchedulingIgnoredDuringExecution") or []
    for term in req_list:
        topo = str(term.get("topologyKey", ""))
        if "rack" in topo:
            return True
    return False


def _derive_workload_id(name: str, labels: dict[str, str], meta: dict[str, Any]) -> str:
    """Resolve logical workload ID from explicit label, K8s controller ownerReferences, or pod name."""
    explicit = labels.get("kube-sim.io/workload-id")
    if explicit:
        return explicit

    owner_refs = [r for r in (meta.get("ownerReferences") or []) if isinstance(r, dict) and r.get("name")]
    if owner_refs:
        primary = next((r for r in owner_refs if r.get("controller") is True), owner_refs[0])
        owner_name = str(primary["name"])
        owner_kind = str(primary.get("kind") or "")
        pod_hash = labels.get("pod-template-hash", "")
        suffix = f"-{pod_hash}"
        if (
            owner_kind == "ReplicaSet"
            and pod_hash
            and owner_name.endswith(suffix)
            and len(owner_name) > len(suffix)
        ):
            return owner_name[: -len(suffix)]
        return owner_name

    return name


def parse_k8s_pod(raw: dict[str, Any]) -> ParsedPod | None:
    """Convert a raw Kubernetes Pod dict into a ParsedPod, or None if terminal/deleting."""
    meta = raw.get("metadata") or {}
    spec = raw.get("spec") or {}
    status = raw.get("status") or {}

    if meta.get("deletionTimestamp"):
        return None

    k8s_phase = str(status.get("phase") or "Pending")
    if k8s_phase in {"Succeeded", "Failed"}:
        return None

    name = str(meta.get("name") or "unknown-pod")
    namespace = str(meta.get("namespace") or "kube-sim-workloads")
    labels: dict[str, str] = {str(k): str(v) for k, v in (meta.get("labels") or {}).items()}
    annotations: dict[str, str] = {
        str(k): str(v) for k, v in (meta.get("annotations") or {}).items()
    }

    workload_id = _derive_workload_id(name, labels, meta)
    workload_type = labels.get("kube-sim.io/workload-type", "pretraining")
    priority_class = labels.get("kube-sim.io/priority-class", "normal")

    pod_group_name = (spec.get("schedulingGroup") or {}).get("podGroupName")
    gang_id = labels.get("kube-sim.io/gang-id") or pod_group_name
    gang_size: int | None = None
    if "kube-sim.io/gang-size" in labels:
        try:
            gang_size = int(labels["kube-sim.io/gang-size"])
        except ValueError:
            gang_size = None

    # Sum container resource requests (falling back to limits per K8s extended resource rules)
    cpu_cores = 0.0
    ram_mib = 0.0
    gpu_resource_name = "none"
    gpu_request = 0

    for container in spec.get("containers") or []:
        res = container.get("resources") or {}
        reqs = res.get("requests") or {}
        lims = res.get("limits") or {}

        cpu_cores += parse_cpu_cores(reqs.get("cpu", lims.get("cpu", 0)))
        ram_mib += parse_memory_mib(reqs.get("memory", lims.get("memory", 0)))

        merged_keys = set(reqs.keys()) | set(lims.keys())
        for key in sorted(merged_keys):
            if key == "nvidia.com/gpu" or key == "nvidia.com/gpu.shared" or key.startswith("nvidia.com/mig-"):
                val = reqs.get(key, lims.get(key, 0))
                try:
                    qty = int(float(str(val)))
                except ValueError:
                    qty = 0
                if qty > 0:
                    gpu_resource_name = key
                    gpu_request += qty

    default_util = "cpu-etl" if gpu_request == 0 else "compute-bound"
    util_profile = annotations.get("kube-sim.io/util-profile") or default_util

    gpu_indices: list[int] = []
    raw_indices = annotations.get("kube-sim.io/gpu-indices", "").strip()
    if raw_indices:
        for tok in raw_indices.split(","):
            tok = tok.strip()
            if tok.isdigit():
                gpu_indices.append(int(tok))

    node_selector: dict[str, str] = {
        str(k): str(v) for k, v in (spec.get("nodeSelector") or {}).items()
    }
    affinity = spec.get("affinity") or {}
    aff_selectors = _extract_node_affinity_selectors(affinity)
    combined_selectors = {**aff_selectors, **node_selector}

    nvlink_contiguous = (
        annotations.get("kube-sim.io/nvlink-contiguous", "").strip().lower() == "true"
        or combined_selectors.get("kube-sim.io/free-nvlink4-island", "").lower() == "true"
    )

    required_node_pool = combined_selectors.get("kube-sim.io/node-pool")
    target_gpu_sku = (
        annotations.get("kube-sim.io/target-gpu-sku")
        or combined_selectors.get("nvidia.com/gpu.product")
        or (POOL_TO_GPU_PRODUCT.get(required_node_pool) if required_node_pool else None)
    )
    if target_gpu_sku == "NONE":
        target_gpu_sku = None

    required_spine = combined_selectors.get("kube-sim.io/spine")
    required_rack = combined_selectors.get("topology.kubernetes.io/rack")
    required_topology = annotations.get("kueue.x-k8s.io/podset-required-topology")
    required_rack_topology = (
        bool(required_rack)
        or _has_rack_pod_affinity(affinity)
        or annotations.get("kube-sim.io/require-same-rack", "").strip().lower() == "true"
        or required_topology == "topology.kubernetes.io/rack"
    )

    # Determine Pod phase & scheduler condition
    node_name_raw = spec.get("nodeName")
    node_name = str(node_name_raw).strip() if node_name_raw else None

    scheduling_gates = spec.get("schedulingGates") or []
    is_scheduling_gated = len(scheduling_gates) > 0
    scheduler_message: str | None = None

    conditions = status.get("conditions") or []
    pod_scheduled_cond = next(
        (c for c in conditions if c.get("type") == "PodScheduled"),
        None,
    )

    if node_name:
        phase: WorkloadPhase = "Running"
    else:
        if pod_scheduled_cond is not None and str(pod_scheduled_cond.get("status", "")).lower() == "false":
            reason = str(pod_scheduled_cond.get("reason") or "")
            scheduler_message = pod_scheduled_cond.get("message")
            if reason == "SchedulingGated" or is_scheduling_gated:
                phase = "Pending"
                is_scheduling_gated = True
                if not scheduler_message:
                    scheduler_message = "Pod is waiting for a scheduling gate"
            elif reason == "Unschedulable":
                phase = "Unschedulable"
            else:
                phase = "Pending"
        elif is_scheduling_gated:
            phase = "Pending"
            scheduler_message = "Pod is waiting for a scheduling gate"
        else:
            phase = "Pending"

    created_at_epoch_ms = parse_timestamp_ms(meta.get("creationTimestamp"))
    tolerations = list(spec.get("tolerations") or [])

    return ParsedPod(
        name=name,
        namespace=namespace,
        workload_id=workload_id,
        workload_type=workload_type,
        priority_class=priority_class,
        util_profile=util_profile,
        phase=phase,
        node_name=node_name,
        scheduler_message=scheduler_message,
        is_scheduling_gated=is_scheduling_gated,
        gang_id=gang_id,
        gang_size=gang_size,
        cpu_cores=cpu_cores,
        ram_mib=ram_mib,
        gpu_resource_name=gpu_resource_name,
        gpu_request=gpu_request,
        gpu_indices=gpu_indices,
        nvlink_contiguous=nvlink_contiguous,
        target_gpu_sku=target_gpu_sku,
        required_spine=required_spine,
        required_rack=required_rack,
        required_node_pool=required_node_pool,
        required_rack_topology=required_rack_topology,
        created_at_epoch_ms=created_at_epoch_ms,
        tolerations=tolerations,
        pod_group_name=pod_group_name,
        required_topology=required_topology,
        preempted=any(
            c.get("type") == "DisruptionTarget" and c.get("status") == "True"
            and c.get("reason") == "PreemptionByScheduler"
            for c in conditions
        ),
    )


def parse_controller_templates(
    controller: dict[str, Any], workload_id: str
) -> list[tuple[ParsedPod, int]]:
    """Read the pod templates and desired parallelism of a Job or JobSet."""
    spec = controller.get("spec") or {}
    meta = controller.get("metadata") or {}
    if controller.get("kind") == "JobSet":
        job_templates = [
            (job.get("name") or "job", (job.get("template") or {}).get("spec") or {},
             job.get("replicas", 1))
            for job in spec.get("replicatedJobs") or []
        ]
    else:
        job_templates = [("job", spec, 1)]

    blueprints = []
    for role, job_spec, replicas in job_templates:
        template = job_spec.get("template") or {}
        template_meta = template.get("metadata") or {}
        labels = {
            **(meta.get("labels") or {}),
            **(template_meta.get("labels") or {}),
            "kube-sim.io/workload-id": workload_id,
        }
        parsed = parse_k8s_pod({
            "metadata": {
                "name": f"{workload_id}:{role}",
                "namespace": meta.get("namespace"),
                "creationTimestamp": meta.get("creationTimestamp"),
                "labels": labels,
                "annotations": template_meta.get("annotations"),
            },
            "spec": template.get("spec"),
        })
        if parsed is not None:
            parsed.virtual = True
            blueprints.append((parsed, replicas * (job_spec.get("parallelism") or 1)))
    return blueprints
