"""Exact wire-protocol Pydantic schemas matching docs/ARCHITECTURE.md Section 5."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

GpuMode = Literal["whole", "mig", "time-sliced", "none"]
WorkloadPhase = Literal["Running", "Pending", "Unschedulable"]

FailureCategory = Literal[
    "NONE",
    "FRAGMENTED_GPU",
    "NVLINK_DOMAIN_SPLIT",
    "STRANDED_BY_CPU",
    "STRANDED_BY_RAM",
    "MIG_PROFILE_MISMATCH",
    "TOPOLOGY_RACK_MISMATCH",
    "INSUFFICIENT_TOTAL_GPU",
    "GANG_QUORUM_WAIT",
    "SCHEDULER_QUEUE",
]

NodeFitCode = Literal[
    "FIT",
    "CPU_ONLY_NODE",
    "WRONG_GPU_SKU",
    "MIG_MODE_MISMATCH",
    "INSUFFICIENT_FREE_GPU",
    "NVLINK_DOMAIN_SPLIT",
    "STRANDED_BY_CPU",
    "STRANDED_BY_RAM",
    "TOPOLOGY_MISMATCH",
]

# Compact 1 Hz WebSocket Tick Tuple:
# [nodeName, cpuUtilPct, ramUtilPct, gpuLineComputePcts[], gpuLineVramPcts[]]
NodeUtilTuple = tuple[str, float, float, list[float], list[float]]


class WireModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GpuLine(WireModel):
    lineId: str
    physicalGpuIndex: int
    nvlinkDomainId: int
    profile: str
    gpuEquivalent: float
    vramCapacityMiB: int
    allocated: bool
    podName: str | None
    workloadId: str | None
    workloadType: str | None
    utilProfile: str | None
    computeUtilPct: float
    vramAllocatedMiB: int
    vramUtilPct: float


class NodeSnapshot(WireModel):
    name: str
    simulatorManaged: bool = False
    spine: str
    rack: str
    zone: str
    nodePool: str
    networkTier: str
    gpuProduct: str
    gpuMode: GpuMode
    migStrategy: str
    physicalGpuCount: int
    nvlinkDomainSize: int
    hourlyCostUsd: float
    ready: bool

    # Host CPU Line
    cpuCapacityCores: float
    cpuAllocatedCores: float
    cpuUtilPct: float

    # Host RAM Line
    ramCapacityMiB: float
    ramAllocatedMiB: float
    ramUtilPct: float

    # Per-GPU / MIG / Time-Sliced Lines
    gpuLines: list[GpuLine]

    # Fast Summary Fields for 5,000-node Canvas & Filtering
    totalGpuEquivalents: float
    allocatedGpuEquivalents: float
    freeGpuEquivalents: float
    freeWholeGpus: int
    avgGpuComputeUtilPct: float
    avgGpuVramUtilPct: float
    isFragmented: bool
    isStrandedByCpuOrRam: bool
    isIdleHoarded: bool
    podCount: int


class WorkloadPodSummary(WireModel):
    name: str
    phase: WorkloadPhase
    nodeName: str | None
    schedulerMessage: str | None


class WorkloadItem(WireModel):
    workloadId: str
    workloadType: str
    priorityClass: str
    utilProfile: str
    phase: WorkloadPhase
    failureCategory: FailureCategory
    schedulerMessage: str | None

    # Gang / Replica Metadata
    isGang: bool
    gangId: str | None
    totalPods: int
    runningPods: int
    pendingPods: int
    unschedulablePods: int

    # Per-Pod Resource Request
    perPodGpuRequest: int
    gpuResourceName: str
    targetGpuSku: str | None
    nvlinkContiguous: bool
    requiredSpine: str | None
    requiredRackTopology: bool
    perPodCpuCores: float
    perPodRamMiB: float
    createdAtEpochMs: int

    pods: list[WorkloadPodSummary]


class SkuBreakdown(WireModel):
    gpuProduct: str
    nodeCount: int
    totalGpus: float
    allocatedGpus: float
    freeGpus: float
    computeUtilPct: float
    fragmentedGpus: float
    strandedGpus: float


class ClusterMetrics(WireModel):
    nodeCount: int
    gpuNodeCount: int
    cpuOnlyNodeCount: int

    totalGpuEquivalents: float
    allocatedGpuEquivalents: float
    freeGpuEquivalents: float

    gpuAllocationPct: float
    gpuComputeUtilPct: float
    gpuVramUtilPct: float
    idleAllocatedWastePct: float

    cpuAllocationPct: float
    cpuUtilPct: float
    ramAllocationPct: float
    ramUtilPct: float

    # Fragmentation & Stranding Math
    expectedFragmentedGpus: float
    fragmentationIndexPct: float
    strandedGpus: float
    idleHoardedGpus: float
    effectiveGoodputScore: float
    totalHourlyCostUsd: float

    # Workload Queue Counts
    runningPods: int
    pendingPods: int
    unschedulablePods: int
    unschedulableByCategory: dict[str, int]
    skuBreakdown: list[SkuBreakdown]


class ClusterSnapshot(WireModel):
    seq: int
    timestampMs: int
    clusterConnected: bool
    activePreset: str | None
    seedingInProgress: bool
    metrics: ClusterMetrics
    nodes: list[NodeSnapshot]
    workloads: list[WorkloadItem]


class SnapshotWsMessage(WireModel):
    type: Literal["snapshot"] = "snapshot"
    snapshot: ClusterSnapshot


class TickWsMessage(WireModel):
    type: Literal["tick"] = "tick"
    seq: int
    timestampMs: int
    clusterConnected: bool
    activePreset: str | None
    seedingInProgress: bool
    metrics: ClusterMetrics
    nodeUtils: list[NodeUtilTuple]


class SeedingStatusWsMessage(WireModel):
    type: Literal["seeding_status"] = "seeding_status"
    seedingInProgress: bool
    presetId: str | None
    message: str


class ScenarioPresetInfo(WireModel):
    presetId: str
    title: str
    nodeCount: int
    description: str


class ScenariosResponse(WireModel):
    presets: list[ScenarioPresetInfo]
    activePreset: str | None
    seedingInProgress: bool
    lastSeedError: str | None


class ScenarioApplyResponse(WireModel):
    status: Literal["accepted"] = "accepted"
    presetId: str
    seedingInProgress: bool
    message: str


class ScenarioNodeCreate(WireModel):
    name: str = Field(max_length=63, pattern=r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")
    type: Literal[
        "cpu-standard", "h100-whole", "a100-whole", "a100-mig", "l40s-whole", "l4-shared"
    ]


class ScenarioFile(WireModel):
    version: Literal[1]
    mode: Literal["live"]
    activePreset: str | None
    nodes: list[dict[str, Any]]
    pods: list[dict[str, Any]]


class HealthResponse(WireModel):
    status: Literal["ok"] = "ok"
    clusterConnected: bool
    activePreset: str | None
    seedingInProgress: bool
    nodeCount: int
    podCount: int
    serverTimeMs: int


class NodeFitEvaluation(WireModel):
    nodeName: str
    spine: str
    rack: str
    fit: bool
    code: NodeFitCode
    detail: str


class WorkloadDiagnosis(WireModel):
    workloadId: str
    failureCategory: FailureCategory
    headline: str
    fitNodeCount: int
    rejectedByCode: dict[str, int]
    nodeEvaluations: list[NodeFitEvaluation]


class YamlManifestResponse(WireModel):
    kind: Literal["Node", "Pod", "Workload"]
    name: str
    namespace: str | None
    yaml: str
    highlights: list[str]
