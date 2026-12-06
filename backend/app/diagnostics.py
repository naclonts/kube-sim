"""Root-cause workload failure classifier and per-node X-Ray diagnostics engine."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from typing import Any

from app.k8s_parser import ParsedNode, ParsedPod
from app.scheduling import WorkloadScheduling
from app.schemas import (
    FailureCategory,
    NodeFitCode,
    NodeFitEvaluation,
    NodeSnapshot,
    WorkloadDiagnosis,
    WorkloadItem,
    WorkloadPhase,
    WorkloadPodSummary,
)

_PHASE_SORT_RANK: dict[WorkloadPhase, int] = {
    "Unschedulable": 0,
    "Pending": 1,
    "Running": 2,
}

_PRIORITY_SORT_RANK: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "normal": 2,
    "spot-opportunistic": 3,
}


def _short_sku(gpu_product: str) -> str:
    if gpu_product.startswith("NVIDIA-"):
        parts = gpu_product.split("-")
        if len(parts) >= 2:
            return parts[1]
    return gpu_product


def _first_untolerated_taint(
    tolerations: list[dict[str, Any]],
    taints: list[dict[str, str]],
) -> dict[str, str] | None:
    for taint in taints:
        t_key = taint.get("key", "")
        t_val = taint.get("value", "")
        t_eff = taint.get("effect", "")
        if t_eff == "PreferNoSchedule":
            continue
        matched = False
        for tol in tolerations:
            tol_op = str(tol.get("operator") or "Equal")
            tol_key = str(tol.get("key") or "")
            tol_val = str(tol.get("value") or "")
            tol_eff = str(tol.get("effect") or "")
            if tol_eff and tol_eff != t_eff:
                continue
            if tol_op == "Exists" and (not tol_key or tol_key == t_key):
                matched = True
                break
            if tol_op == "Equal" and tol_key == t_key and tol_val == t_val:
                matched = True
                break
        if not matched:
            return taint
    return None


@dataclass(slots=True)
class NodeEvalCacheEntry:
    name: str
    spine: str
    rack: str
    zone: str
    node_pool: str
    gpu_product: str
    gpu_mode: str
    physical_gpu_count: int
    nvlink_domain_size: int
    free_whole_gpus: int
    free_gpu_equivalents: float
    max_domain_free_whole_gpus: int
    domain_free_counts: tuple[int, ...]
    free_shared_slots: int
    total_shared_slots: int
    free_mig_by_profile: dict[str, int]
    total_mig_by_profile: dict[str, int]
    free_cpu_cores: float
    cpu_capacity_cores: float
    free_ram_mib: float
    ram_capacity_mib: float
    free_nvlink4_label_false: bool
    taints: list[dict[str, str]]


class ClusterDiagnosticIndex:
    """Precomputed node capacity index enabling <4 ms 5,000-node X-Ray evaluations."""

    def __init__(
        self,
        nodes: list[NodeSnapshot],
        parsed_nodes_by_name: dict[str, ParsedNode],
    ) -> None:
        self.entries: list[NodeEvalCacheEntry] = []
        for snap in nodes:
            pnode = parsed_nodes_by_name.get(snap.name)
            domain_free: dict[int, int] = defaultdict(int)
            free_mig: dict[str, int] = defaultdict(int)
            total_mig: dict[str, int] = defaultdict(int)
            free_shared = 0
            total_shared = 0

            for line in snap.gpuLines:
                if snap.gpuMode == "whole":
                    if not line.allocated:
                        domain_free[line.nvlinkDomainId] += 1
                elif snap.gpuMode == "mig":
                    total_mig[line.profile] += 1
                    if not line.allocated:
                        free_mig[line.profile] += 1
                elif snap.gpuMode == "time-sliced":
                    total_shared += 1
                    if not line.allocated:
                        free_shared += 1

            num_domains = (
                max(1, snap.physicalGpuCount // max(1, snap.nvlinkDomainSize))
                if snap.gpuMode == "whole" and snap.physicalGpuCount > 0
                else 0
            )
            dom_tuple = tuple(domain_free.get(d, 0) for d in range(num_domains))
            max_dom_free = max(dom_tuple) if dom_tuple else 0

            nvlink4_false = (
                pnode is not None
                and pnode.labels.get("kube-sim.io/free-nvlink4-island", "").lower() == "false"
            )

            self.entries.append(
                NodeEvalCacheEntry(
                    name=snap.name,
                    spine=snap.spine,
                    rack=snap.rack,
                    zone=snap.zone,
                    node_pool=snap.nodePool,
                    gpu_product=snap.gpuProduct,
                    gpu_mode=snap.gpuMode,
                    physical_gpu_count=snap.physicalGpuCount,
                    nvlink_domain_size=snap.nvlinkDomainSize,
                    free_whole_gpus=snap.freeWholeGpus,
                    free_gpu_equivalents=snap.freeGpuEquivalents,
                    max_domain_free_whole_gpus=max_dom_free,
                    domain_free_counts=dom_tuple,
                    free_shared_slots=free_shared,
                    total_shared_slots=total_shared,
                    free_mig_by_profile=dict(free_mig),
                    total_mig_by_profile=dict(total_mig),
                    free_cpu_cores=max(0.0, snap.cpuCapacityCores - snap.cpuAllocatedCores),
                    cpu_capacity_cores=snap.cpuCapacityCores,
                    free_ram_mib=max(0.0, snap.ramCapacityMiB - snap.ramAllocatedMiB),
                    ram_capacity_mib=snap.ramCapacityMiB,
                    free_nvlink4_label_false=nvlink4_false,
                    taints=pnode.taints if pnode is not None else [],
                )
            )


def _evaluate_single_node_for_pod(
    entry: NodeEvalCacheEntry,
    rep_pod: ParsedPod,
) -> tuple[bool, NodeFitCode, str, int]:
    """Evaluate a single node for `rep_pod`, returning (fit, code, detail, max_pods_packable)."""
    gpu_req = rep_pod.gpu_request
    res_name = rep_pod.gpu_resource_name

    # 1. CPU-only node check when workload requests GPUs
    if gpu_req > 0 and (entry.gpu_mode == "none" or entry.physical_gpu_count <= 0):
        return (False, "CPU_ONLY_NODE", "CPU-only node (0 GPUs installed)", 0)

    # 2. Target GPU SKU check
    if rep_pod.target_gpu_sku and entry.gpu_product != rep_pod.target_gpu_sku:
        return (
            False,
            "WRONG_GPU_SKU",
            f"Has {_short_sku(entry.gpu_product)} (needs {_short_sku(rep_pod.target_gpu_sku)})",
            0,
        )

    # 3. Node-pool mismatch check if explicitly constrained
    if rep_pod.required_node_pool and entry.node_pool != rep_pod.required_node_pool:
        if entry.gpu_mode == "none" and gpu_req > 0:
            return (False, "CPU_ONLY_NODE", "CPU-only node (0 GPUs installed)", 0)
        if rep_pod.required_node_pool.endswith("-mig") or entry.gpu_mode == "mig":
            return (
                False,
                "MIG_MODE_MISMATCH",
                f"Pool {entry.node_pool} (needs {rep_pod.required_node_pool})",
                0,
            )
        return (
            False,
            "TOPOLOGY_MISMATCH",
            f"Pool {entry.node_pool} (requires {rep_pod.required_node_pool})",
            0,
        )

    # 4. Explicit spine/rack/taint constraints
    if rep_pod.required_spine and entry.spine != rep_pod.required_spine:
        return (
            False,
            "TOPOLOGY_MISMATCH",
            f"In {entry.spine} (requires {rep_pod.required_spine})",
            0,
        )
    if rep_pod.required_rack and entry.rack != rep_pod.required_rack:
        return (
            False,
            "TOPOLOGY_MISMATCH",
            f"In {entry.rack} (requires {rep_pod.required_rack})",
            0,
        )
    taint = _first_untolerated_taint(rep_pod.tolerations, entry.taints)
    if taint is not None:
        name = taint.get("key", "taint")
        if value := taint.get("value"):
            name += f"={value}"
        if effect := taint.get("effect"):
            name += f":{effect}"
        return (False, "UNTOLERATED_TAINT", f"Untolerated node taint ({name})", 0)

    # 5. GPU mode & free GPU slot checks
    gpu_pods_packable = 999999
    if gpu_req > 0:
        short_sku = _short_sku(entry.gpu_product)
        if res_name == "nvidia.com/gpu":
            if entry.gpu_mode != "whole":
                return (
                    False,
                    "MIG_MODE_MISMATCH",
                    f"Node in {entry.gpu_mode} mode (needs whole {short_sku} GPUs)",
                    0,
                )
            if entry.free_whole_gpus < gpu_req:
                return (
                    False,
                    "INSUFFICIENT_FREE_GPU",
                    f"{entry.free_whole_gpus}/{entry.physical_gpu_count} free {short_sku} GPUs (needs {gpu_req})",
                    0,
                )
            # 6. NVLink island contiguity check
            if rep_pod.nvlink_contiguous and gpu_req > 1:
                if (
                    entry.max_domain_free_whole_gpus < gpu_req
                    or entry.nvlink_domain_size < gpu_req
                    or (gpu_req == 4 and entry.free_nvlink4_label_false)
                ):
                    split_str = "+".join(str(c) for c in entry.domain_free_counts) or "0"
                    return (
                        False,
                        "NVLINK_DOMAIN_SPLIT",
                        f"{entry.free_whole_gpus} free {short_sku} GPUs split ({split_str}) across NVLink islands (needs {gpu_req} contiguous)",
                        0,
                    )
                gpu_pods_packable = sum(c // gpu_req for c in entry.domain_free_counts)
            else:
                gpu_pods_packable = entry.free_whole_gpus // gpu_req

        elif res_name.startswith("nvidia.com/mig-"):
            req_prof = res_name.removeprefix("nvidia.com/mig-")
            if entry.gpu_mode != "mig":
                return (
                    False,
                    "MIG_MODE_MISMATCH",
                    f"Node in {entry.gpu_mode} mode (needs MIG {req_prof})",
                    0,
                )
            tot_prof = entry.total_mig_by_profile.get(req_prof, 0)
            free_prof = entry.free_mig_by_profile.get(req_prof, 0)
            if tot_prof == 0 or free_prof == 0:
                return (
                    False,
                    "MIG_MODE_MISMATCH",
                    f"0/{tot_prof} free {req_prof} MIG slices on node (needs {gpu_req})",
                    0,
                )
            if free_prof < gpu_req:
                return (
                    False,
                    "INSUFFICIENT_FREE_GPU",
                    f"{free_prof}/{tot_prof} free {req_prof} MIG slices (needs {gpu_req})",
                    0,
                )
            gpu_pods_packable = free_prof // gpu_req

        elif res_name == "nvidia.com/gpu.shared":
            if entry.gpu_mode != "time-sliced":
                return (
                    False,
                    "MIG_MODE_MISMATCH",
                    f"Node in {entry.gpu_mode} mode (needs time-sliced shared GPU)",
                    0,
                )
            if entry.free_shared_slots < gpu_req:
                return (
                    False,
                    "INSUFFICIENT_FREE_GPU",
                    f"{entry.free_shared_slots}/{entry.total_shared_slots} free shared GPU slots (needs {gpu_req})",
                    0,
                )
            gpu_pods_packable = entry.free_shared_slots // gpu_req

    # 7. Host CPU stranding check
    if rep_pod.cpu_cores > 0 and entry.free_cpu_cores + 1e-6 < rep_pod.cpu_cores:
        stranded_note = (
            f"; {entry.free_whole_gpus or entry.free_gpu_equivalents:g} free GPUs stranded"
            if entry.free_gpu_equivalents > 0
            else ""
        )
        return (
            False,
            "STRANDED_BY_CPU",
            f"{entry.free_cpu_cores:.0f}/{entry.cpu_capacity_cores:.0f} free vCPU (needs {rep_pod.cpu_cores:.0f} vCPU{stranded_note})",
            0,
        )

    # 8. Host RAM stranding check
    if rep_pod.ram_mib > 0 and entry.free_ram_mib + 1e-3 < rep_pod.ram_mib:
        free_gib = entry.free_ram_mib / 1024.0
        req_gib = rep_pod.ram_mib / 1024.0
        stranded_note = (
            f"; {entry.free_whole_gpus or entry.free_gpu_equivalents:g} free GPUs stranded"
            if entry.free_gpu_equivalents > 0
            else ""
        )
        return (
            False,
            "STRANDED_BY_RAM",
            f"{free_gib:.0f} GiB free RAM (needs {req_gib:.0f} GiB{stranded_note})",
            0,
        )

    cpu_pods = int(entry.free_cpu_cores // rep_pod.cpu_cores) if rep_pod.cpu_cores > 0 else 999999
    ram_pods = int(entry.free_ram_mib // rep_pod.ram_mib) if rep_pod.ram_mib > 0 else 999999
    packable = max(1, min(gpu_pods_packable, cpu_pods, ram_pods))

    if gpu_req > 0 and entry.gpu_mode == "whole":
        fit_detail = (
            f"Fits ({entry.free_whole_gpus}/{entry.physical_gpu_count} free {_short_sku(entry.gpu_product)} GPUs, "
            f"{entry.free_cpu_cores:.0f}c, {entry.free_ram_mib / 1024.0:.0f}Gi free)"
        )
    elif gpu_req > 0:
        fit_detail = (
            f"Fits ({entry.free_gpu_equivalents:g} GPU-eq free, "
            f"{entry.free_cpu_cores:.0f}c, {entry.free_ram_mib / 1024.0:.0f}Gi free)"
        )
    else:
        fit_detail = f"Fits ({entry.free_cpu_cores:.0f}c, {entry.free_ram_mib / 1024.0:.0f}Gi free)"

    return (True, "FIT", fit_detail, packable)


def diagnose_workload(
    workload: WorkloadItem,
    rep_pod: ParsedPod,
    all_workload_pods: list[ParsedPod],
    diag_index: ClusterDiagnosticIndex,
    node_rack_by_name: dict[str, str],
) -> WorkloadDiagnosis:
    """Run full cluster-wide X-Ray node fit classification + root-cause diagnosis."""
    raw_evals: list[tuple[NodeEvalCacheEntry, bool, NodeFitCode, str, int]] = []
    packable_by_domain: dict[str, int] = defaultdict(int)
    topology = rep_pod.required_topology

    def domain_for(entry: NodeEvalCacheEntry) -> str:
        if topology == "kube-sim.io/spine":
            return entry.spine
        if topology == "kubernetes.io/hostname":
            return entry.name
        if topology == "topology.kubernetes.io/zone":
            return entry.zone
        return entry.rack

    domains_by_node = {entry.name: domain_for(entry) for entry in diag_index.entries}

    # Count already-running members toward the required topology domain.
    for p in all_workload_pods:
        if p.phase == "Running" and p.node_name:
            domain = domains_by_node.get(p.node_name) or node_rack_by_name.get(p.node_name)
            if domain:
                packable_by_domain[domain] += 1

    for entry in diag_index.entries:
        fit, code, detail, packable = _evaluate_single_node_for_pod(entry, rep_pod)
        if fit:
            packable_by_domain[domains_by_node[entry.name]] += packable
        raw_evals.append((entry, fit, code, detail, packable))

    enforce_domain_quorum = (
        (bool(topology) or (workload.requiredRackTopology and rep_pod.required_rack is None))
        and workload.totalPods > 1
        and workload.phase != "Running"
    )
    needed_in_domain = workload.totalPods

    evaluations: list[NodeFitEvaluation] = []
    rejected_by_code: Counter[str] = Counter()
    fit_count = 0
    had_individual_fit_rejected_by_rack = False

    for entry, fit, code, detail, _ in raw_evals:
        domain = domains_by_node[entry.name]
        if fit and enforce_domain_quorum and packable_by_domain[domain] < needed_in_domain:
            fit = False
            code = "TOPOLOGY_MISMATCH"
            detail = (
                f"{domain} fits at most {packable_by_domain[domain]}/{needed_in_domain} pods "
                "(requires a single topology domain)"
            )
            had_individual_fit_rejected_by_rack = True

        if fit:
            fit_count += 1
        else:
            rejected_by_code[code] += 1

        evaluations.append(
            NodeFitEvaluation(
                nodeName=entry.name,
                spine=entry.spine,
                rack=entry.rack,
                fit=fit,
                code=code,
                detail=detail,
            )
        )

    failure_cat = _determine_failure_category(
        workload=workload,
        rep_pod=rep_pod,
        diag_index=diag_index,
        rejected_by_code=rejected_by_code,
        fit_count=fit_count,
        had_individual_fit_rejected_by_rack=had_individual_fit_rejected_by_rack,
    )

    headline = _build_diagnosis_headline(
        workload=workload,
        rep_pod=rep_pod,
        failure_cat=failure_cat,
        fit_count=fit_count,
        rejected_by_code=rejected_by_code,
        diag_index=diag_index,
    )

    return WorkloadDiagnosis(
        workloadId=workload.workloadId,
        failureCategory=failure_cat,
        headline=headline,
        fitNodeCount=fit_count,
        rejectedByCode=dict(rejected_by_code),
        nodeEvaluations=evaluations,
    )


def _matching_cluster_free_gpu_units(
    rep_pod: ParsedPod,
    diag_index: ClusterDiagnosticIndex,
) -> int:
    """Count total free matching GPU units across SKU/mode-compatible nodes in the cluster."""
    res_name = rep_pod.gpu_resource_name
    total = 0
    for entry in diag_index.entries:
        if rep_pod.target_gpu_sku and entry.gpu_product != rep_pod.target_gpu_sku:
            continue
        if res_name == "nvidia.com/gpu" and entry.gpu_mode == "whole":
            total += entry.free_whole_gpus
        elif res_name == "nvidia.com/gpu.shared" and entry.gpu_mode == "time-sliced":
            total += entry.free_shared_slots
        elif res_name.startswith("nvidia.com/mig-") and entry.gpu_mode == "mig":
            prof = res_name.removeprefix("nvidia.com/mig-")
            total += entry.free_mig_by_profile.get(prof, 0)
    return total


def _determine_failure_category(
    workload: WorkloadItem,
    rep_pod: ParsedPod,
    diag_index: ClusterDiagnosticIndex,
    rejected_by_code: Counter[str],
    fit_count: int,
    had_individual_fit_rejected_by_rack: bool,
) -> FailureCategory:
    if workload.admissionStatus == "Preempted":
        return "PREEMPTED"
    if workload.admissionStatus == "QuotaQueued":
        return "QUOTA_QUEUED"
    if workload.phase == "Running":
        return "NONE"

    if workload.admissionStatus == "GangWaiting" and (fit_count or workload.phase == "Pending"):
        return "GANG_QUORUM_WAIT"

    if workload.phase == "Pending":
        return "SCHEDULER_QUEUE"

    # Workload is Unschedulable: determine root-cause FailureCategory
    res_name = rep_pod.gpu_resource_name
    gpu_req = rep_pod.gpu_request

    if fit_count == 0 and rejected_by_code.get("UNTOLERATED_TAINT") and any(
        entry.taints and _evaluate_single_node_for_pod(replace(entry, taints=[]), rep_pod)[0]
        for entry in diag_index.entries
    ):
        return "UNTOLERATED_TAINT"

    # 1. MIG profile mismatch: requests nvidia.com/mig-* and 0 matching slices free
    if res_name.startswith("nvidia.com/mig-"):
        free_matching = _matching_cluster_free_gpu_units(rep_pod, diag_index)
        any_other_gpu_free = any(e.free_gpu_equivalents > 0 for e in diag_index.entries)
        if free_matching < gpu_req and any_other_gpu_free:
            return "MIG_PROFILE_MISMATCH"

    # 2. NVLink domain split: nodes of matching SKU have enough free GPUs, blocked by split islands
    if rejected_by_code.get("NVLINK_DOMAIN_SPLIT", 0) > 0 and fit_count == 0:
        return "NVLINK_DOMAIN_SPLIT"

    # 3. CPU / RAM stranding: nodes had enough GPUs, blocked by CPU or RAM
    cpu_stranded = rejected_by_code.get("STRANDED_BY_CPU", 0)
    ram_stranded = rejected_by_code.get("STRANDED_BY_RAM", 0)
    if (cpu_stranded > 0 or ram_stranded > 0) and fit_count == 0:
        return "STRANDED_BY_CPU" if cpu_stranded >= ram_stranded else "STRANDED_BY_RAM"

    # 4. Topology / rack / spine mismatch
    if had_individual_fit_rejected_by_rack:
        return "TOPOLOGY_RACK_MISMATCH"
    if (rep_pod.required_spine or rep_pod.required_rack or workload.requiredRackTopology) and fit_count == 0:
        if rejected_by_code.get("TOPOLOGY_MISMATCH", 0) > 0:
            # Verify whether relaxing spine/rack selector allows at least one node in the cluster to fit
            relaxed_pod = replace(
                rep_pod,
                required_spine=None,
                required_rack=None,
                required_rack_topology=False,
            )
            relaxed_fits = sum(
                1 for e in diag_index.entries if _evaluate_single_node_for_pod(e, relaxed_pod)[0]
            )
            if relaxed_fits > 0:
                return "TOPOLOGY_RACK_MISMATCH"

    # 5. GPU Fragmentation vs Insufficient Total GPU
    if gpu_req > 0:
        global_free_units = _matching_cluster_free_gpu_units(rep_pod, diag_index)
        total_needed_units = max(1, workload.unschedulablePods) * gpu_req
        if global_free_units >= total_needed_units and fit_count == 0:
            return "FRAGMENTED_GPU"
        return "INSUFFICIENT_TOTAL_GPU"

    if cpu_stranded >= ram_stranded and cpu_stranded > 0:
        return "STRANDED_BY_CPU"
    if ram_stranded > 0:
        return "STRANDED_BY_RAM"
    return "INSUFFICIENT_TOTAL_GPU"


def _build_diagnosis_headline(
    workload: WorkloadItem,
    rep_pod: ParsedPod,
    failure_cat: FailureCategory,
    fit_count: int,
    rejected_by_code: Counter[str],
    diag_index: ClusterDiagnosticIndex,
) -> str:
    sku_label = _short_sku(rep_pod.target_gpu_sku) if rep_pod.target_gpu_sku else "GPU"
    free_units = _matching_cluster_free_gpu_units(rep_pod, diag_index)

    if failure_cat == "QUOTA_QUEUED":
        return workload.schedulerMessage or f"Waiting for admission to {workload.queueName or 'the Kueue queue'}."

    if failure_cat == "PREEMPTED":
        return workload.schedulerMessage or "The scheduler preempted this workload."

    if workload.phase == "Running":
        return (
            f"Running ({workload.runningPods}/{workload.totalPods} pods active); "
            f"{fit_count} nodes can currently fit an additional replica."
        )

    if failure_cat == "GANG_QUORUM_WAIT":
        req_pods = workload.totalPods
        return (
            f"Gang quorum held: requires {req_pods} co-scheduled pods "
            f"({req_pods * rep_pod.gpu_request} {sku_label} GPUs total), "
            f"only {fit_count} nodes currently satisfy per-pod placement."
        )

    if failure_cat == "SCHEDULER_QUEUE":
        return f"Queued in scheduler ({fit_count} candidate nodes currently fit)."

    if failure_cat == "FRAGMENTED_GPU":
        insuff = rejected_by_code.get("INSUFFICIENT_FREE_GPU", 0)
        return (
            f"GPU Fragmentation: {free_units} matching {sku_label} GPUs are free cluster-wide, "
            f"but scattered across {insuff} partially occupied nodes — 0 nodes have {rep_pod.gpu_request} free GPUs together."
        )

    if failure_cat == "NVLINK_DOMAIN_SPLIT":
        split_cnt = rejected_by_code.get("NVLINK_DOMAIN_SPLIT", 0)
        return (
            f"Sub-node NVLink Split: {split_cnt} {sku_label} nodes have >= {rep_pod.gpu_request} free GPUs, "
            f"but split across separate NVLink islands instead of a single {rep_pod.gpu_request}-GPU domain."
        )

    if failure_cat == "STRANDED_BY_CPU":
        cnt = rejected_by_code.get("STRANDED_BY_CPU", 0)
        return (
            f"GPUs Stranded by Host CPU: {cnt} nodes have enough free {sku_label} GPUs "
            f"but < {rep_pod.cpu_cores:.0f} free vCPUs to host the pod."
        )

    if failure_cat == "STRANDED_BY_RAM":
        cnt = rejected_by_code.get("STRANDED_BY_RAM", 0)
        return (
            f"GPUs Stranded by Host RAM: {cnt} nodes have enough free {sku_label} GPUs "
            f"but < {rep_pod.ram_mib / 1024.0:.0f} GiB free memory."
        )

    if failure_cat == "MIG_PROFILE_MISMATCH":
        prof = rep_pod.gpu_resource_name.removeprefix("nvidia.com/mig-")
        return (
            f"MIG Profile Mismatch: 0 free '{prof}' MIG slices available across MIG nodes "
            "(other MIG slice sizes or whole GPUs cannot satisfy this profile without repartitioning)."
        )

    if failure_cat == "TOPOLOGY_RACK_MISMATCH":
        return (
            f"Topology Affinity Mismatch: cluster has {free_units} free matching GPUs globally, "
            "but rack/spine co-location constraints cannot be satisfied in a single topology domain."
        )

    if failure_cat == "UNTOLERATED_TAINT":
        return "Node taints block placement on otherwise eligible nodes."

    return (
        f"Insufficient Capacity: needs {max(1, workload.unschedulablePods) * rep_pod.gpu_request} "
        f"{sku_label} GPU units, only {free_units} free across matching nodes."
    )


def build_workloads_and_diagnoses(
    pods: list[ParsedPod],
    diag_index: ClusterDiagnosticIndex,
    node_rack_by_name: dict[str, str],
    scheduling: dict[str, WorkloadScheduling] | None = None,
) -> tuple[list[WorkloadItem], dict[str, tuple[ParsedPod, list[ParsedPod]]]]:
    """Group pods into WorkloadItems, classify non-Running workloads, and sort deterministically."""
    by_wl: dict[str, list[ParsedPod]] = defaultdict(list)
    for pod in pods:
        by_wl[pod.workload_id].append(pod)

    workloads: list[WorkloadItem] = []
    wl_pods_lookup: dict[str, tuple[ParsedPod, list[ParsedPod]]] = {}

    for wl_id, wl_pods in by_wl.items():
        workload_scheduling = (scheduling or {}).get(wl_id, WorkloadScheduling())
        wl_pods_sorted = sorted(wl_pods, key=lambda p: p.name)
        running_cnt = sum(1 for p in wl_pods_sorted if p.phase == "Running")
        pending_cnt = sum(1 for p in wl_pods_sorted if p.phase == "Pending")
        unsched_cnt = sum(1 for p in wl_pods_sorted if p.phase == "Unschedulable")
        pending_cnt = max(pending_cnt, workload_scheduling.desired_pods)

        if unsched_cnt > 0:
            wl_phase: WorkloadPhase = "Unschedulable"
        elif pending_cnt > 0:
            wl_phase = "Pending"
        else:
            wl_phase = "Running"

        # Pick representative pod (prefer unschedulable -> pending -> first pod)
        rep_pod = min(
            wl_pods_sorted,
            key=lambda p: (_PHASE_SORT_RANK[p.phase], -p.gpu_request, -p.cpu_cores, -p.ram_mib),
        )

        sched_msg = workload_scheduling.message or next(
            (p.scheduler_message for p in wl_pods_sorted if p.scheduler_message),
            None,
        )

        gang_id = next((p.gang_id for p in wl_pods_sorted if p.gang_id), None)
        declared_gang_size = next((p.gang_size for p in wl_pods_sorted if p.gang_size), None)
        total_pods = max(len(wl_pods_sorted), declared_gang_size or 0,
                         workload_scheduling.desired_pods, workload_scheduling.gang_min_count or 0)
        is_gang = gang_id is not None or bool(workload_scheduling.gang_min_count) or (
            workload_scheduling.kind in {"Job", "JobSet"} and workload_scheduling.desired_pods > 1
        )

        created_ms = min((p.created_at_epoch_ms for p in wl_pods_sorted if p.created_at_epoch_ms > 0), default=0)

        pod_summaries = [
            WorkloadPodSummary(
                name=p.name,
                phase=p.phase,
                nodeName=p.node_name,
                schedulerMessage=p.scheduler_message,
            )
            for p in wl_pods_sorted if not p.virtual
        ]

        item = WorkloadItem(
            workloadId=wl_id,
            workloadType=rep_pod.workload_type,
            priorityClass=rep_pod.priority_class,
            utilProfile=rep_pod.util_profile,
            phase=wl_phase,
            failureCategory="NONE",
            schedulerMessage=sched_msg,
            controllerKind=workload_scheduling.kind,
            schedulerStrategy=workload_scheduling.strategy,
            queueName=workload_scheduling.queue_name,
            admissionStatus=workload_scheduling.admission_status,
            schedulingDetails=workload_scheduling.details,
            isGang=is_gang,
            gangId=gang_id,
            totalPods=total_pods,
            runningPods=running_cnt,
            pendingPods=pending_cnt,
            unschedulablePods=unsched_cnt,
            perPodGpuRequest=rep_pod.gpu_request,
            gpuResourceName=rep_pod.gpu_resource_name,
            targetGpuSku=rep_pod.target_gpu_sku,
            nvlinkContiguous=rep_pod.nvlink_contiguous,
            requiredSpine=rep_pod.required_spine,
            requiredRackTopology=rep_pod.required_rack_topology,
            perPodCpuCores=round(rep_pod.cpu_cores, 2),
            perPodRamMiB=round(rep_pod.ram_mib, 1),
            createdAtEpochMs=created_ms,
            pods=pod_summaries,
        )

        if item.admissionStatus == "Preempted":
            item.failureCategory = "PREEMPTED"
        elif item.admissionStatus == "QuotaQueued":
            item.failureCategory = "QUOTA_QUEUED"
        elif wl_phase != "Running":
            diag = diagnose_workload(
                workload=item,
                rep_pod=rep_pod,
                all_workload_pods=wl_pods_sorted,
                diag_index=diag_index,
                node_rack_by_name=node_rack_by_name,
            )
            item.failureCategory = diag.failureCategory

        workloads.append(item)
        wl_pods_lookup[wl_id] = (rep_pod, wl_pods_sorted)

    workloads.sort(
        key=lambda w: (
            _PHASE_SORT_RANK[w.phase],
            _PRIORITY_SORT_RANK.get(w.priorityClass, 9),
            w.workloadId,
        )
    )
    return workloads, wl_pods_lookup
