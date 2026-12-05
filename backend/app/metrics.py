"""FGD Fragmentation (ATC '23), CPU/RAM Stranding, and ClusterMetrics engine."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from app.config import SKU_DISPLAY_ORDER
from app.diagnostics import ClusterDiagnosticIndex, NodeEvalCacheEntry
from app.schemas import ClusterMetrics, NodeSnapshot, SkuBreakdown, WorkloadItem
from app.simulator import TickSimulationResult

# Representative whole-GPU pod demand archetypes:
# (gpu_count, cpu_cores, ram_mib, nvlink_contiguous, popularity_weight)
# Note: 1-GPU baseline uses 4 vCPU / 16 GiB RAM matching ARCHITECTURE.md strandedGpus threshold.
_WHOLE_GPU_ARCHETYPES: tuple[tuple[int, float, float, bool, float], ...] = (
    (1, 4.0, 16384.0, False, 0.15),
    (2, 16.0, 65536.0, True, 0.20),
    (4, 32.0, 131072.0, True, 0.35),
    (8, 64.0, 262144.0, True, 0.30),
)


def compute_node_fgd_fragmented_gpus(
    node: NodeSnapshot,
    entry: NodeEvalCacheEntry,
) -> float:
    """Compute expected fragmented GPU-equivalents F_n on `node` across target pod archetypes."""
    free_eq = node.freeGpuEquivalents
    if free_eq <= 0.0 or node.gpuMode == "none":
        return 0.0

    # Cause 1 (Stranding): <4 free vCPU or <16 GiB free RAM blocks even a 1-GPU baseline pod
    if node.isStrandedByCpuOrRam:
        return free_eq

    if node.gpuMode == "whole":
        compatible = [
            arch
            for arch in _WHOLE_GPU_ARCHETYPES
            if arch[0] <= node.physicalGpuCount
            and arch[1] <= node.cpuCapacityCores
            and arch[2] <= node.ramCapacityMiB
        ]
        if not compatible:
            return 0.0

        weight_sum = sum(a[4] for a in compatible)
        frag_expected = 0.0
        free_whole = node.freeWholeGpus

        for k_gpu, req_cpu, req_ram, req_contig, raw_w in compatible:
            w = raw_w / weight_sum
            if req_contig and node.nvlinkDomainSize >= k_gpu and k_gpu > 1:
                gpu_pods = sum(c // k_gpu for c in entry.domain_free_counts)
            else:
                gpu_pods = free_whole // k_gpu
            cpu_pods = int(entry.free_cpu_cores // req_cpu)
            ram_pods = int(entry.free_ram_mib // req_ram)
            packable_pods = min(gpu_pods, cpu_pods, ram_pods)
            usable_gpus = packable_pods * k_gpu
            frag_m = max(0.0, float(free_whole - usable_gpus))
            frag_expected += w * frag_m

        return round(min(free_eq, frag_expected), 4)

    if node.gpuMode == "time-sliced":
        free_slots = entry.free_shared_slots
        if free_slots <= 0:
            return 0.0
        slot_eq = free_eq / free_slots
        # Evaluate 1-slot (4c, 16Gi, w=0.65) and 2-slot (8c, 32Gi, w=0.35) shared archetypes
        p1 = min(free_slots, int(entry.free_cpu_cores // 4.0), int(entry.free_ram_mib // 16384.0))
        p2 = min(
            free_slots // 2,
            int(entry.free_cpu_cores // 8.0),
            int(entry.free_ram_mib // 32768.0),
        )
        frag_slots = 0.65 * max(0, free_slots - p1) + 0.35 * max(0, free_slots - 2 * p2)
        return round(min(free_eq, frag_slots * slot_eq), 4)

    if node.gpuMode == "mig":
        # Check per-physical-GPU partial MIG occupation + CPU/RAM packing limits
        per_phys_total: dict[int, float] = defaultdict(float)
        per_phys_free: dict[int, float] = defaultdict(float)
        for line in node.gpuLines:
            per_phys_total[line.physicalGpuIndex] += line.gpuEquivalent
            if not line.allocated:
                per_phys_free[line.physicalGpuIndex] += line.gpuEquivalent

        frag_mig = 0.0
        for g_idx, tot_g in per_phys_total.items():
            free_g = per_phys_free.get(g_idx, 0.0)
            if 0.0 < free_g < tot_g - 1e-4:
                # Partially occupied physical MIG GPU cannot fit larger/reconfigured profiles
                frag_mig += 0.55 * free_g

        # Also check if host CPU/RAM caps total simultaneously usable 4c/16Gi slices
        free_slice_count = sum(1 for l in node.gpuLines if not l.allocated)
        if free_slice_count > 0:
            max_host_slices = min(
                int(entry.free_cpu_cores // 4.0),
                int(entry.free_ram_mib // 16384.0),
            )
            if max_host_slices < free_slice_count:
                blocked_frac = (free_slice_count - max_host_slices) / free_slice_count
                frag_mig = max(frag_mig, free_eq * blocked_frac)

        return round(min(free_eq, frag_mig), 4)

    return 0.0


@dataclass(slots=True)
class StaticClusterMetrics:
    node_count: int
    gpu_node_count: int
    cpu_only_node_count: int
    total_gpu_equivalents: float
    allocated_gpu_equivalents: float
    free_gpu_equivalents: float
    gpu_allocation_pct: float
    cpu_allocation_pct: float
    ram_allocation_pct: float
    expected_fragmented_gpus: float
    fragmentation_index_pct: float
    stranded_gpus: float
    total_hourly_cost_usd: float
    running_pods: int
    pending_pods: int
    unschedulable_pods: int
    unschedulable_by_category: dict[str, int]
    sku_static: list[SkuBreakdown]


def compute_static_cluster_metrics(
    nodes: list[NodeSnapshot],
    diag_index: ClusterDiagnosticIndex,
    workloads: list[WorkloadItem],
) -> StaticClusterMetrics:
    """Compute structural cluster metrics, FGD fragmentation, stranding, and mutates node.isFragmented."""
    node_count = len(nodes)
    gpu_node_count = 0
    total_gpu_eq = 0.0
    alloc_gpu_eq = 0.0
    free_gpu_eq = 0.0

    total_cpu_cap = 0.0
    total_cpu_alloc = 0.0
    total_ram_cap = 0.0
    total_ram_alloc = 0.0

    expected_frag_gpus = 0.0
    stranded_gpus = 0.0
    total_hourly_cost = 0.0

    sku_nodes: dict[str, int] = defaultdict(int)
    sku_total: dict[str, float] = defaultdict(float)
    sku_alloc: dict[str, float] = defaultdict(float)
    sku_free: dict[str, float] = defaultdict(float)
    sku_frag: dict[str, float] = defaultdict(float)
    sku_stranded: dict[str, float] = defaultdict(float)

    for node, entry in zip(nodes, diag_index.entries):
        total_cpu_cap += node.cpuCapacityCores
        total_cpu_alloc += node.cpuAllocatedCores
        total_ram_cap += node.ramCapacityMiB
        total_ram_alloc += node.ramAllocatedMiB
        total_hourly_cost += node.hourlyCostUsd

        if node.gpuMode != "none" and node.physicalGpuCount > 0:
            gpu_node_count += 1
            total_gpu_eq += node.totalGpuEquivalents
            alloc_gpu_eq += node.allocatedGpuEquivalents
            free_gpu_eq += node.freeGpuEquivalents

            f_n = compute_node_fgd_fragmented_gpus(node, entry)
            expected_frag_gpus += f_n
            node.isFragmented = (
                node.freeGpuEquivalents > 0.0
                and (f_n / node.freeGpuEquivalents) >= 0.50
            )

            s_n = node.freeGpuEquivalents if node.isStrandedByCpuOrRam else 0.0
            stranded_gpus += s_n

            sku = node.gpuProduct
            sku_nodes[sku] += 1
            sku_total[sku] += node.totalGpuEquivalents
            sku_alloc[sku] += node.allocatedGpuEquivalents
            sku_free[sku] += node.freeGpuEquivalents
            sku_frag[sku] += f_n
            sku_stranded[sku] += s_n
        else:
            node.isFragmented = False

    cpu_only_count = node_count - gpu_node_count
    gpu_alloc_pct = (100.0 * alloc_gpu_eq / total_gpu_eq) if total_gpu_eq > 0 else 0.0
    cpu_alloc_pct = (100.0 * total_cpu_alloc / total_cpu_cap) if total_cpu_cap > 0 else 0.0
    ram_alloc_pct = (100.0 * total_ram_alloc / total_ram_cap) if total_ram_cap > 0 else 0.0

    phi_pct = (100.0 * expected_frag_gpus / free_gpu_eq) if free_gpu_eq > 0 else 0.0
    phi_pct = min(100.0, max(0.0, phi_pct))

    running_pods = 0
    pending_pods = 0
    unschedulable_pods = 0
    unsched_by_cat: dict[str, int] = defaultdict(int)

    for wl in workloads:
        running_pods += wl.runningPods
        pending_pods += wl.pendingPods
        unschedulable_pods += wl.unschedulablePods
        if wl.unschedulablePods > 0 and wl.failureCategory != "NONE":
            unsched_by_cat[wl.failureCategory] += wl.unschedulablePods

    ordered_skus = [s for s in SKU_DISPLAY_ORDER if s in sku_nodes] + sorted(
        s for s in sku_nodes if s not in SKU_DISPLAY_ORDER
    )
    sku_static = [
        SkuBreakdown(
            gpuProduct=sku,
            nodeCount=sku_nodes[sku],
            totalGpus=round(sku_total[sku], 2),
            allocatedGpus=round(sku_alloc[sku], 2),
            freeGpus=round(sku_free[sku], 2),
            computeUtilPct=0.0,
            fragmentedGpus=round(sku_frag[sku], 2),
            strandedGpus=round(sku_stranded[sku], 2),
        )
        for sku in ordered_skus
    ]

    return StaticClusterMetrics(
        node_count=node_count,
        gpu_node_count=gpu_node_count,
        cpu_only_node_count=cpu_only_count,
        total_gpu_equivalents=round(total_gpu_eq, 2),
        allocated_gpu_equivalents=round(alloc_gpu_eq, 2),
        free_gpu_equivalents=round(free_gpu_eq, 2),
        gpu_allocation_pct=round(min(100.0, gpu_alloc_pct), 2),
        cpu_allocation_pct=round(min(100.0, cpu_alloc_pct), 2),
        ram_allocation_pct=round(min(100.0, ram_alloc_pct), 2),
        expected_fragmented_gpus=round(expected_frag_gpus, 2),
        fragmentation_index_pct=round(phi_pct, 2),
        stranded_gpus=round(stranded_gpus, 2),
        total_hourly_cost_usd=round(total_hourly_cost, 2),
        running_pods=running_pods,
        pending_pods=pending_pods,
        unschedulable_pods=unschedulable_pods,
        unschedulable_by_category=dict(unsched_by_cat),
        sku_static=sku_static,
    )


def compose_cluster_metrics(
    static: StaticClusterMetrics,
    sim: TickSimulationResult,
) -> ClusterMetrics:
    """Combine structural cluster metrics with 1 Hz simulated utilization in O(1)."""
    gpu_comp_pct = sim.cluster_gpu_compute_pct
    gpu_vram_pct = sim.cluster_gpu_vram_pct
    idle_waste_pct = round(max(0.0, static.gpu_allocation_pct - gpu_comp_pct), 2)

    if static.total_gpu_equivalents > 0:
        alloc_eff = (
            min(100.0, (gpu_comp_pct / static.gpu_allocation_pct) * 100.0)
            if static.gpu_allocation_pct > 0
            else 0.0
        )
        anti_frag = 100.0 - static.fragmentation_index_pct
        sched_denom = static.running_pods + static.unschedulable_pods
        sched_health = (100.0 * static.running_pods / sched_denom) if sched_denom > 0 else 100.0
        goodput = (
            0.55 * gpu_comp_pct
            + 0.20 * alloc_eff
            + 0.15 * anti_frag
            + 0.10 * sched_health
        )
        goodput_score = round(min(100.0, max(0.0, goodput)), 2)
    else:
        goodput_score = 0.0

    sku_breakdown = [
        SkuBreakdown(
            gpuProduct=s.gpuProduct,
            nodeCount=s.nodeCount,
            totalGpus=s.totalGpus,
            allocatedGpus=s.allocatedGpus,
            freeGpus=s.freeGpus,
            computeUtilPct=sim.sku_compute_util_pct.get(s.gpuProduct, 0.0),
            fragmentedGpus=s.fragmentedGpus,
            strandedGpus=s.strandedGpus,
        )
        for s in static.sku_static
    ]

    return ClusterMetrics(
        nodeCount=static.node_count,
        gpuNodeCount=static.gpu_node_count,
        cpuOnlyNodeCount=static.cpu_only_node_count,
        totalGpuEquivalents=static.total_gpu_equivalents,
        allocatedGpuEquivalents=static.allocated_gpu_equivalents,
        freeGpuEquivalents=static.free_gpu_equivalents,
        gpuAllocationPct=static.gpu_allocation_pct,
        gpuComputeUtilPct=gpu_comp_pct,
        gpuVramUtilPct=gpu_vram_pct,
        idleAllocatedWastePct=idle_waste_pct,
        cpuAllocationPct=static.cpu_allocation_pct,
        cpuUtilPct=sim.cluster_cpu_util_pct,
        ramAllocationPct=static.ram_allocation_pct,
        ramUtilPct=sim.cluster_ram_util_pct,
        expectedFragmentedGpus=static.expected_fragmented_gpus,
        fragmentationIndexPct=static.fragmentation_index_pct,
        strandedGpus=static.stranded_gpus,
        idleHoardedGpus=sim.idle_hoarded_gpus,
        effectiveGoodputScore=goodput_score,
        totalHourlyCostUsd=static.total_hourly_cost_usd,
        runningPods=static.running_pods,
        pendingPods=static.pending_pods,
        unschedulablePods=static.unschedulable_pods,
        unschedulableByCategory=static.unschedulable_by_category,
        skuBreakdown=sku_breakdown,
    )
