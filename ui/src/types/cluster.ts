export type GpuMode = "whole" | "mig" | "time-sliced" | "none";
export type WorkloadPhase = "Running" | "Pending" | "Unschedulable";
export type SchedulingStrategyId = "kueue" | "k8s-native" | "raw";
export type ScoringProfileId = "spread" | "binpack";
export type ControllerKind = "Pod" | "Job" | "JobSet" | "Deployment";

export const WORKLOAD_GPU_RESOURCES = {
  "nvidia.com/gpu": "Whole GPUs",
  "nvidia.com/gpu.shared": "Shared GPU slots",
  "nvidia.com/mig-1g.10gb": "MIG 1g.10gb",
  "nvidia.com/mig-2g.20gb": "MIG 2g.20gb",
  "nvidia.com/mig-3g.40gb": "MIG 3g.40gb",
  "nvidia.com/mig-7g.80gb": "MIG 7g.80gb",
} as const;

export interface WorkloadForm {
  kind: Exclude<ControllerKind, "Pod">;
  name: string;
  replicas: number;
  gpuResource: keyof typeof WORKLOAD_GPU_RESOURCES | null;
  gpusPerReplica: number;
}

export type WorkloadCreateRequest = { form: WorkloadForm } | { yaml: string };

export const NODE_TYPES = {
  "cpu-standard": "CPU only",
  "h100-whole": "H100 · 8 GPUs",
  "a100-whole": "A100 · 8 GPUs",
  "a100-mig": "A100 · MIG",
  "l40s-whole": "L40S · 4 GPUs",
  "l4-shared": "L4 · Shared",
} as const;

export type NodeType = keyof typeof NODE_TYPES;

export type FailureCategory =
  | "NONE"
  | "FRAGMENTED_GPU"
  | "NVLINK_DOMAIN_SPLIT"
  | "STRANDED_BY_CPU"
  | "STRANDED_BY_RAM"
  | "MIG_PROFILE_MISMATCH"
  | "TOPOLOGY_RACK_MISMATCH"
  | "UNTOLERATED_TAINT"
  | "INSUFFICIENT_TOTAL_GPU"
  | "GANG_QUORUM_WAIT"
  | "SCHEDULER_QUEUE"
  | "QUOTA_QUEUED"
  | "PREEMPTED";

export interface SchedulingStrategyInfo {
  strategyId: SchedulingStrategyId;
  title: string;
  description: string;
}

export interface QueueSummary {
  name: string;
  localQueueName: string;
  cohort: string | null;
  pendingWorkloads: number;
  admittedWorkloads: number;
  quotaGpuAllocated: number;
  quotaGpuNominal: number;
  borrowedGpu: number;
}

export interface ScenarioApplyRequest {
  strategy?: SchedulingStrategyId;
  scoringProfile?: ScoringProfileId;
}

export type NodeFitCode =
  | "FIT"
  | "CPU_ONLY_NODE"
  | "WRONG_GPU_SKU"
  | "MIG_MODE_MISMATCH"
  | "INSUFFICIENT_FREE_GPU"
  | "NVLINK_DOMAIN_SPLIT"
  | "STRANDED_BY_CPU"
  | "STRANDED_BY_RAM"
  | "TOPOLOGY_MISMATCH"
  | "UNTOLERATED_TAINT";

export interface GpuLine {
  lineId: string;
  physicalGpuIndex: number;
  nvlinkDomainId: number;
  profile: string;
  gpuEquivalent: number;
  vramCapacityMiB: number;
  allocated: boolean;
  podName: string | null;
  workloadId: string | null;
  workloadType: string | null;
  utilProfile: string | null;
  computeUtilPct: number;
  vramAllocatedMiB: number;
  vramUtilPct: number;
}

export interface NodeSnapshot {
  name: string;
  simulatorManaged?: boolean;
  spine: string;
  rack: string;
  zone: string;
  nodePool: string;
  networkTier: string;
  gpuProduct: string;
  gpuMode: GpuMode;
  migStrategy: string;
  physicalGpuCount: number;
  nvlinkDomainSize: number;
  hourlyCostUsd: number;
  ready: boolean;

  // Host CPU Line
  cpuCapacityCores: number;
  cpuAllocatedCores: number;
  cpuUtilPct: number;

  // Host RAM Line
  ramCapacityMiB: number;
  ramAllocatedMiB: number;
  ramUtilPct: number;

  // Per-GPU / MIG / Time-Sliced Lines
  gpuLines: GpuLine[];

  // Fast Summary Fields for 5,000-node Canvas & Filtering
  totalGpuEquivalents: number;
  allocatedGpuEquivalents: number;
  freeGpuEquivalents: number;
  freeWholeGpus: number;
  avgGpuComputeUtilPct: number;
  avgGpuVramUtilPct: number;
  isFragmented: boolean;
  isStrandedByCpuOrRam: boolean;
  isIdleHoarded: boolean;
  podCount: number;
}

export interface WorkloadPodSummary {
  name: string;
  phase: WorkloadPhase;
  nodeName: string | null;
  schedulerMessage: string | null;
}

export interface SchedulingObjectRef {
  apiVersion: string;
  kind: string;
  name: string;
  namespace: string | null;
}

export interface WorkloadSchedulingDetails {
  conditions: {
    type: string;
    status: string;
    reason: string | null;
    message: string | null;
  }[];
  assignments: {
    name: string;
    flavors: Record<string, string>;
    topologyLevels: string[];
    topologyDomains: { count: number; values: string[] }[];
  }[];
  objects: SchedulingObjectRef[];
}

export interface WorkloadItem {
  workloadId: string;
  workloadType: string;
  priorityClass: string;
  utilProfile: string;
  phase: WorkloadPhase;
  failureCategory: FailureCategory;
  schedulerMessage: string | null;

  // Strategy & Controller Metadata
  controllerKind: ControllerKind;
  schedulerStrategy: SchedulingStrategyId;
  queueName: string | null;
  admissionStatus: string | null;
  schedulingDetails?: WorkloadSchedulingDetails | null;

  // Gang / Replica Metadata
  isGang: boolean;
  gangId: string | null;
  totalPods: number;
  runningPods: number;
  pendingPods: number;
  unschedulablePods: number;

  // Per-Pod Resource Request
  perPodGpuRequest: number;
  gpuResourceName: string;
  targetGpuSku: string | null;
  nvlinkContiguous: boolean;
  requiredSpine: string | null;
  requiredRackTopology: boolean;
  perPodCpuCores: number;
  perPodRamMiB: number;
  createdAtEpochMs: number;

  pods: WorkloadPodSummary[];
}

export interface SkuBreakdown {
  gpuProduct: string;
  nodeCount: number;
  totalGpus: number;
  allocatedGpus: number;
  freeGpus: number;
  computeUtilPct: number;
  fragmentedGpus: number;
  strandedGpus: number;
}

export interface ClusterMetrics {
  nodeCount: number;
  gpuNodeCount: number;
  cpuOnlyNodeCount: number;

  totalGpuEquivalents: number;
  allocatedGpuEquivalents: number;
  freeGpuEquivalents: number;

  gpuAllocationPct: number;
  gpuComputeUtilPct: number;
  gpuVramUtilPct: number;
  idleAllocatedWastePct: number;

  cpuAllocationPct: number;
  cpuUtilPct: number;
  ramAllocationPct: number;
  ramUtilPct: number;

  // Fragmentation & Stranding Math
  expectedFragmentedGpus: number;
  fragmentationIndexPct: number;
  strandedGpus: number;
  idleHoardedGpus: number;
  effectiveGoodputScore: number;
  totalHourlyCostUsd: number;

  // Workload Queue Counts
  runningPods: number;
  pendingPods: number;
  unschedulablePods: number;
  unschedulableByCategory: Record<string, number>;
  skuBreakdown: SkuBreakdown[];
}

export interface ClusterSnapshot {
  seq: number;
  timestampMs: number;
  clusterConnected: boolean;
  activePreset: string | null;
  activeStrategy: SchedulingStrategyId;
  scoringProfile: ScoringProfileId;
  strategies: SchedulingStrategyInfo[];
  seedingInProgress: boolean;
  metrics: ClusterMetrics;
  nodes: NodeSnapshot[];
  workloads: WorkloadItem[];
  queues: QueueSummary[];
}

// [nodeName, cpuUtilPct, ramUtilPct, gpuLineComputePcts[], gpuLineVramPcts[]]
export type NodeUtilTuple = [string, number, number, number[], number[]];

export interface SnapshotWsMessage {
  type: "snapshot";
  snapshot: ClusterSnapshot;
}

export interface TickWsMessage {
  type: "tick";
  seq: number;
  timestampMs: number;
  clusterConnected: boolean;
  activePreset: string | null;
  activeStrategy: SchedulingStrategyId;
  scoringProfile: ScoringProfileId;
  seedingInProgress: boolean;
  metrics: ClusterMetrics;
  nodeUtils: NodeUtilTuple[];
}

export interface SeedingStatusWsMessage {
  type: "seeding_status";
  seedingInProgress: boolean;
  presetId: string | null;
  strategyId?: SchedulingStrategyId | null;
  scoringProfile?: ScoringProfileId | null;
  message: string;
}

export type ServerWsMessage =
  | SnapshotWsMessage
  | TickWsMessage
  | SeedingStatusWsMessage;

export interface ScenarioPresetInfo {
  presetId: string;
  title: string;
  nodeCount: number;
  description: string;
}

export interface ScenariosResponse {
  presets: ScenarioPresetInfo[];
  activePreset: string | null;
  activeStrategy: SchedulingStrategyId;
  scoringProfile: ScoringProfileId;
  strategies: SchedulingStrategyInfo[];
  seedingInProgress: boolean;
  lastSeedError: string | null;
}

export interface HealthResponse {
  status: "ok";
  clusterConnected: boolean;
  activePreset: string | null;
  seedingInProgress: boolean;
  nodeCount: number;
  podCount: number;
  serverTimeMs: number;
}

export interface NodeFitEvaluation {
  nodeName: string;
  spine: string;
  rack: string;
  fit: boolean;
  code: NodeFitCode;
  detail: string;
}

export interface WorkloadDiagnosis {
  workloadId: string;
  failureCategory: FailureCategory;
  headline: string;
  fitNodeCount: number;
  rejectedByCode: Record<string, number>;
  nodeEvaluations: NodeFitEvaluation[];
}

// UI-level view & filter types
export type CanvasColorMode =
  | "util-vs-alloc"
  | "waste"
  | "stranding-frag"
  | "sku"
  | "xray";

export type NodeQuickFilter =
  | "all"
  | "fragmented"
  | "stranded"
  | "idle-hoarded"
  | "free-gpu"
  | "xray-fit"
  | "xray-nearmiss";

export type NodeSortBy =
  | "topology"
  | "gpu-util-desc"
  | "idle-waste-desc"
  | "free-gpu-desc"
  | "cpu-util-desc";

export interface NodeFilterState {
  search: string;
  quickFilter: NodeQuickFilter;
  sku: string; // "all" or exact gpuProduct
  mode: "all" | GpuMode;
  spine: string | null;
  rack: string | null;
  xrayCode: NodeFitCode | null;
  sortBy: NodeSortBy;
}

export type ConnectionState =
  | "connecting"
  | "live"
  | "reconnecting"
  | "backend-unreachable"
  | "offline-preview";

export interface YamlManifestResponse {
  kind: string;
  name: string;
  namespace: string | null;
  yaml: string;
  highlights: string[];
}

export type YamlKind = "node" | "pod" | "workload";

export type YamlTarget =
  | { kind: "node" | "pod"; name: string; related?: never }
  | { kind: "workload"; name: string; related?: SchedulingObjectRef };
