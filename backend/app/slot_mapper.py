"""Deterministic GPU / MIG / Time-Sliced slot builder and bound Pod mapper."""

from __future__ import annotations

from collections import defaultdict

from app.k8s_parser import ParsedNode, ParsedPod, parse_mig_profile_spec
from app.schemas import GpuLine, NodeSnapshot


def _build_unallocated_gpu_lines(node: ParsedNode) -> list[GpuLine]:
    """Construct the ordered GpuLine list for a node prior to pod binding."""
    if node.gpu_mode == "none" or node.physical_gpu_count <= 0:
        return []

    domain_size = node.nvlink_domain_size if node.nvlink_domain_size > 0 else 1
    lines: list[GpuLine] = []

    if node.gpu_mode == "whole":
        for g in range(node.physical_gpu_count):
            lines.append(
                GpuLine(
                    lineId=f"gpu-{g}",
                    physicalGpuIndex=g,
                    nvlinkDomainId=g // domain_size,
                    profile="whole",
                    gpuEquivalent=1.0,
                    vramCapacityMiB=node.gpu_memory_mib,
                    allocated=False,
                    podName=None,
                    workloadId=None,
                    workloadType=None,
                    utilProfile=None,
                    computeUtilPct=0.0,
                    vramAllocatedMiB=0,
                    vramUtilPct=0.0,
                )
            )
        return lines

    if node.gpu_mode == "mig":
        if node.mig_layout:
            sorted_entries = sorted(node.mig_layout, key=lambda item: int(item.get("gpu", 0)))
            for entry in sorted_entries:
                g = int(entry.get("gpu", 0))
                slices = entry.get("slices") or []
                for idx, raw_prof in enumerate(slices):
                    prof = str(raw_prof).strip()
                    gpu_eq, vram_mib = parse_mig_profile_spec(prof)
                    lines.append(
                        GpuLine(
                            lineId=f"gpu-{g}/mig-{idx}",
                            physicalGpuIndex=g,
                            nvlinkDomainId=g // domain_size,
                            profile=prof,
                            gpuEquivalent=gpu_eq,
                            vramCapacityMiB=vram_mib,
                            allocated=False,
                            podName=None,
                            workloadId=None,
                            workloadType=None,
                            utilProfile=None,
                            computeUtilPct=0.0,
                            vramAllocatedMiB=0,
                            vramUtilPct=0.0,
                        )
                    )
        else:
            # Fallback: synthesize deterministic layout from allocatable MIG slice counts
            flat_profiles: list[str] = []
            for prof in sorted(node.allocatable_mig_counts.keys()):
                flat_profiles.extend([prof] * node.allocatable_mig_counts[prof])
            per_gpu_idx: dict[int, int] = defaultdict(int)
            for i, prof in enumerate(flat_profiles):
                g = i % max(1, node.physical_gpu_count)
                s_idx = per_gpu_idx[g]
                per_gpu_idx[g] += 1
                gpu_eq, vram_mib = parse_mig_profile_spec(prof)
                lines.append(
                    GpuLine(
                        lineId=f"gpu-{g}/mig-{s_idx}",
                        physicalGpuIndex=g,
                        nvlinkDomainId=g // domain_size,
                        profile=prof,
                        gpuEquivalent=gpu_eq,
                        vramCapacityMiB=vram_mib,
                        allocated=False,
                        podName=None,
                        workloadId=None,
                        workloadType=None,
                        utilProfile=None,
                        computeUtilPct=0.0,
                        vramAllocatedMiB=0,
                        vramUtilPct=0.0,
                    )
                )
        return lines

    if node.gpu_mode == "time-sliced":
        replicas = max(1, node.time_slice_replicas)
        prof_name = f"shared-1/{replicas}"
        gpu_eq = round(1.0 / replicas, 4)
        vram_mib = max(1, node.gpu_memory_mib // replicas)
        for g in range(node.physical_gpu_count):
            for s in range(replicas):
                lines.append(
                    GpuLine(
                        lineId=f"gpu-{g}/slice-{s}",
                        physicalGpuIndex=g,
                        nvlinkDomainId=g // domain_size,
                        profile=prof_name,
                        gpuEquivalent=gpu_eq,
                        vramCapacityMiB=vram_mib,
                        allocated=False,
                        podName=None,
                        workloadId=None,
                        workloadType=None,
                        utilProfile=None,
                        computeUtilPct=0.0,
                        vramAllocatedMiB=0,
                        vramUtilPct=0.0,
                    )
                )
        return lines

    return lines


def _assign_pod_to_lines(node: ParsedNode, lines: list[GpuLine], pod: ParsedPod) -> list[int]:
    """Select deterministic line indices on `lines` to allocate to `pod`."""
    needed = pod.gpu_request
    if needed <= 0 or not lines:
        return []

    chosen: list[int] = []
    chosen_set: set[int] = set()

    if pod.gpu_resource_name == "nvidia.com/gpu":
        # 1. Honor explicit kube-sim.io/gpu-indices first if valid & unallocated
        if pod.gpu_indices:
            phys_to_line = {
                line.physicalGpuIndex: idx
                for idx, line in enumerate(lines)
                if line.profile == "whole" and not line.allocated
            }
            for requested_gpu in pod.gpu_indices:
                if len(chosen) >= needed:
                    break
                line_idx = phys_to_line.get(requested_gpu)
                if line_idx is not None and line_idx not in chosen_set:
                    chosen.append(line_idx)
                    chosen_set.add(line_idx)

        rem = needed - len(chosen)
        if rem > 0:
            # 2. Prefer contiguous single-NVLink-domain packing when requested or natural
            if pod.nvlink_contiguous and node.nvlink_domain_size > 1:
                by_domain: dict[int, list[int]] = defaultdict(list)
                for idx, line in enumerate(lines):
                    if line.profile == "whole" and not line.allocated and idx not in chosen_set:
                        by_domain[line.nvlinkDomainId].append(idx)
                for dom_id in sorted(by_domain.keys()):
                    avail = by_domain[dom_id]
                    if len(avail) >= rem:
                        for idx in avail[:rem]:
                            chosen.append(idx)
                            chosen_set.add(idx)
                        rem = 0
                        break

        # 3. Deterministic sequential fallback
        if rem > 0:
            for idx, line in enumerate(lines):
                if len(chosen) >= needed:
                    break
                if line.profile == "whole" and not line.allocated and idx not in chosen_set:
                    chosen.append(idx)
                    chosen_set.add(idx)
        return chosen

    if pod.gpu_resource_name.startswith("nvidia.com/mig-"):
        target_profile = pod.gpu_resource_name.removeprefix("nvidia.com/mig-")
        if pod.gpu_indices:
            for req_idx in pod.gpu_indices:
                if len(chosen) >= needed:
                    break
                if (
                    0 <= req_idx < len(lines)
                    and not lines[req_idx].allocated
                    and lines[req_idx].profile == target_profile
                    and req_idx not in chosen_set
                ):
                    chosen.append(req_idx)
                    chosen_set.add(req_idx)

        for idx, line in enumerate(lines):
            if len(chosen) >= needed:
                break
            if not line.allocated and line.profile == target_profile and idx not in chosen_set:
                chosen.append(idx)
                chosen_set.add(idx)
        return chosen

    if pod.gpu_resource_name == "nvidia.com/gpu.shared":
        if pod.gpu_indices:
            for req_idx in pod.gpu_indices:
                if len(chosen) >= needed:
                    break
                if (
                    0 <= req_idx < len(lines)
                    and not lines[req_idx].allocated
                    and line_is_shared(lines[req_idx])
                    and req_idx not in chosen_set
                ):
                    chosen.append(req_idx)
                    chosen_set.add(req_idx)

        for idx, line in enumerate(lines):
            if len(chosen) >= needed:
                break
            if not line.allocated and line_is_shared(line) and idx not in chosen_set:
                chosen.append(idx)
                chosen_set.add(idx)
        return chosen

    return chosen


def line_is_shared(line: GpuLine) -> bool:
    return line.profile.startswith("shared-")


def build_node_snapshot(
    node: ParsedNode,
    bound_pods: list[ParsedPod],
) -> tuple[NodeSnapshot, list[tuple[ParsedPod, list[int]]]]:
    """Build a NodeSnapshot and return (snapshot, [(pod, assigned_line_indices), ...])."""
    sorted_pods = sorted(bound_pods, key=lambda p: (p.created_at_epoch_ms, p.name))
    lines = _build_unallocated_gpu_lines(node)

    cpu_allocated = 0.0
    ram_allocated = 0.0
    pod_line_bindings: list[tuple[ParsedPod, list[int]]] = []

    for pod in sorted_pods:
        cpu_allocated += pod.cpu_cores
        ram_allocated += pod.ram_mib
        assigned_indices = _assign_pod_to_lines(node, lines, pod)
        for idx in assigned_indices:
            line = lines[idx]
            line.allocated = True
            line.podName = pod.name
            line.workloadId = pod.workload_id
            line.workloadType = pod.workload_type
            line.utilProfile = pod.util_profile
            line.vramAllocatedMiB = line.vramCapacityMiB
        pod_line_bindings.append((pod, assigned_indices))

    if node.gpu_mode == "whole":
        total_gpu_eq = float(node.physical_gpu_count)
        alloc_gpu_eq = float(sum(1 for l in lines if l.allocated))
        free_gpu_eq = float(node.physical_gpu_count - int(alloc_gpu_eq))
        free_whole_gpus = int(free_gpu_eq)
    elif node.gpu_mode == "time-sliced":
        total_gpu_eq = float(node.physical_gpu_count)
        alloc_gpu_eq = round(sum(l.gpuEquivalent for l in lines if l.allocated), 4)
        free_gpu_eq = round(max(0.0, total_gpu_eq - alloc_gpu_eq), 4)
        free_whole_gpus = 0
    elif node.gpu_mode == "mig":
        total_gpu_eq = round(sum(l.gpuEquivalent for l in lines), 4)
        alloc_gpu_eq = round(sum(l.gpuEquivalent for l in lines if l.allocated), 4)
        free_gpu_eq = round(max(0.0, total_gpu_eq - alloc_gpu_eq), 4)
        free_whole_gpus = 0
    else:
        total_gpu_eq = 0.0
        alloc_gpu_eq = 0.0
        free_gpu_eq = 0.0
        free_whole_gpus = 0

    free_cpu = node.cpu_capacity_cores - cpu_allocated
    free_ram = node.ram_capacity_mib - ram_allocated
    is_stranded = free_gpu_eq > 0.0 and (free_cpu < 4.0 or free_ram < 16384.0)

    snapshot = NodeSnapshot(
        name=node.name,
        spine=node.spine,
        rack=node.rack,
        zone=node.zone,
        nodePool=node.node_pool,
        networkTier=node.network_tier,
        gpuProduct=node.gpu_product,
        gpuMode=node.gpu_mode,
        migStrategy=node.mig_strategy,
        physicalGpuCount=node.physical_gpu_count,
        nvlinkDomainSize=node.nvlink_domain_size,
        hourlyCostUsd=round(node.hourly_cost_usd, 2),
        ready=node.ready,
        cpuCapacityCores=round(node.cpu_capacity_cores, 2),
        cpuAllocatedCores=round(cpu_allocated, 2),
        cpuUtilPct=0.0,
        ramCapacityMiB=round(node.ram_capacity_mib, 1),
        ramAllocatedMiB=round(ram_allocated, 1),
        ramUtilPct=0.0,
        gpuLines=lines,
        totalGpuEquivalents=round(total_gpu_eq, 2),
        allocatedGpuEquivalents=round(alloc_gpu_eq, 2),
        freeGpuEquivalents=round(free_gpu_eq, 2),
        freeWholeGpus=free_whole_gpus,
        avgGpuComputeUtilPct=0.0,
        avgGpuVramUtilPct=0.0,
        isFragmented=False,  # Populated precisely by FGD engine
        isStrandedByCpuOrRam=is_stranded,
        isIdleHoarded=False,  # Populated precisely by utilization simulator
        podCount=len(sorted_pods),
    )
    return snapshot, pod_line_bindings
