import type {
  ClusterMetrics,
  ClusterSnapshot,
  FailureCategory,
  GpuLine,
  NodeFitCode,
  NodeFitEvaluation,
  NodeSnapshot,
  NodeType,
  NodeUtilTuple,
  QueueSummary,
  SchedulingStrategyId,
  SchedulingStrategyInfo,
  ScenarioPresetInfo,
  ScoringProfileId,
  SkuBreakdown,
  WorkloadDiagnosis,
  WorkloadItem,
} from "../types/cluster";

export const OFFLINE_STRATEGIES: SchedulingStrategyInfo[] = [
  { strategyId: "kueue", title: "Kueue", description: "Cohort quotas and topology-aware admission." },
  { strategyId: "k8s-native", title: "K8s Native Gang", description: "All-or-nothing PodGroup scheduling." },
  { strategyId: "raw", title: "Raw Scheduler", description: "Independent scheduling for each pod." },
];

type OfflineWorkload = Omit<
  WorkloadItem,
  "controllerKind" | "schedulerStrategy" | "queueName" | "admissionStatus"
>;

export function describeOfflineWorkload(
  workload: OfflineWorkload,
  strategy: SchedulingStrategyId
): WorkloadItem {
  const training = workload.workloadType === "pretraining" || workload.workloadType === "finetuning";
  const opportunistic = workload.utilProfile === "idle-hoarder" || workload.priorityClass === "spot-opportunistic";
  const waitingForGang = workload.failureCategory === "GANG_QUORUM_WAIT" ||
    (workload.isGang && workload.runningPods > 0 && workload.unschedulablePods > 0);
  const item: WorkloadItem = {
    ...workload,
    controllerKind: training ? "Job" : "Deployment",
    schedulerStrategy: strategy,
    queueName: null,
    admissionStatus: null,
  };

  if (strategy === "raw") {
    if (workload.failureCategory !== "GANG_QUORUM_WAIT") return item;
    return {
      ...item,
      phase: "Unschedulable",
      failureCategory: "INSUFFICIENT_TOTAL_GPU",
      schedulerMessage: "Waiting for nodes with enough capacity for individual replicas.",
      pendingPods: 0,
      unschedulablePods: item.totalPods - item.runningPods,
    };
  }

  if (strategy === "kueue") {
    item.queueName = opportunistic ? "lq-opportunistic" : training ? "lq-training" : "lq-inference";
    item.admissionStatus = workload.phase === "Running" ? "Admitted" : "PodsReadyWait";
    if (workload.workloadId === "wl-gang-moe-64gpu-quorum") item.controllerKind = "JobSet";
  } else if (item.isGang) {
    item.admissionStatus = workload.phase === "Running" ? "GangScheduled" : "GangWaiting";
  }

  if (!waitingForGang) return item;
  return {
    ...item,
    phase: "Pending",
    failureCategory: strategy === "kueue" ? "QUOTA_QUEUED" : "GANG_QUORUM_WAIT",
    schedulerMessage: strategy === "kueue"
      ? "Kueue is waiting for quota and topology capacity for the entire workload."
      : "The PodGroup is waiting for enough nodes to schedule the entire gang.",
    admissionStatus: strategy === "kueue" ? "QuotaQueued" : "GangWaiting",
    runningPods: 0,
    pendingPods: item.totalPods,
    unschedulablePods: 0,
    pods: [],
  };
}

export function summarizeOfflineQueues(
  nodes: NodeSnapshot[],
  workloads: WorkloadItem[],
  strategy: SchedulingStrategyId
): QueueSummary[] {
  if (strategy !== "kueue") return [];
  const admitted = new Map(workloads.filter((workload) => workload.queueName &&
    ["Admitted", "PodsReadyWait"].includes(workload.admissionStatus ?? ""))
    .map((workload) => [workload.workloadId, workload.queueName]));
  const allocatedByQueue = new Map<string, number>();
  let capacity = 0;
  for (const node of nodes) {
    for (const line of node.gpuLines) {
      const queue = line.workloadId && admitted.get(line.workloadId);
      if (line.allocated && !queue) continue;
      capacity += line.gpuEquivalent;
      if (line.allocated && queue) {
        allocatedByQueue.set(queue, (allocatedByQueue.get(queue) ?? 0) + line.gpuEquivalent);
      }
    }
  }

  const trainingQuota = Math.floor(capacity * 0.6);
  const inferenceQuota = Math.floor(capacity * 0.3);
  return ([
    ["training", trainingQuota],
    ["inference", inferenceQuota],
    ["opportunistic", capacity - trainingQuota - inferenceQuota],
  ] as const).map(([queue, quota]) => {
    const localQueueName = `lq-${queue}`;
    const matching = workloads.filter((workload) => workload.queueName === localQueueName);
    const countAdmitted = matching.filter((workload) => admitted.has(workload.workloadId)).length;
    const allocated = allocatedByQueue.get(localQueueName) ?? 0;
    return {
      name: `cq-${queue}`,
      localQueueName,
      cohort: "gpu-fleet",
      pendingWorkloads: matching.length - countAdmitted,
      admittedWorkloads: countAdmitted,
      quotaGpuAllocated: roundGpu(allocated),
      quotaGpuNominal: roundGpu(quota),
      borrowedGpu: roundGpu(Math.max(0, allocated - quota)),
    };
  });
}

const roundGpu = (value: number): number => Math.round(value * 100) / 100;

export const OFFLINE_PRESETS: ScenarioPresetInfo[] = [
  {
    presetId: "empty",
    title: "Empty Cluster",
    nodeCount: 0,
    description: "Start with no nodes or workloads and build a small scenario.",
  },
  {
    presetId: "default-500",
    title: "Balanced Fleet (500 Nodes)",
    nodeCount: 500,
    description:
      "4 Spines × 20 Racks across H100, A100 (Whole & MIG), L40S, L4 Shared, and CPU hosts with all 5 scheduling failure archetypes.",
  },
  {
    presetId: "fragmented-hotspot",
    title: "Fragmented Hotspot (500 Nodes)",
    nodeCount: 500,
    description:
      "Heavy post-churn GPU fragmentation, dual-island NVLink splits, L40S CPU/RAM stranding, and high idle-hoarder ratio.",
  },
  {
    presetId: "stress-2500",
    title: "Scale Test (2,500 Nodes)",
    nodeCount: 2500,
    description:
      "8 Spines × 64 Racks scale preset with ~14,000 GPU/MIG lines and multi-gang queue contention.",
  },
  {
    presetId: "stress-5000",
    title: "Max Scale Stress (5,000 Nodes)",
    nodeCount: 5000,
    description:
      "10 Spines × 125 Racks maximum high-density 60fps stress test with 5,000 nodes and ~28,000 GPU/MIG lines.",
  },
];

function mulberry32(seed: number): () => number {
  let t = seed >>> 0;
  return () => {
    t += 0x6d2b79f5;
    let r = Math.imul(t ^ (t >>> 15), 1 | t);
    r ^= r + Math.imul(r ^ (r >>> 7), 61 | r);
    return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
  };
}

function profileTargets(
  profile: string | null,
  phaseOffset: number,
  tickSec: number
): { compute: number; vram: number; cpuFactor: number } {
  const wave = Math.sin(tickSec * 0.45 + phaseOffset);
  const fast = Math.cos(tickSec * 1.15 + phaseOffset * 1.7);
  switch (profile) {
    case "compute-bound":
      return {
        compute: Math.max(72, Math.min(99, 88 + wave * 5.5 + fast * 2)),
        vram: Math.max(76, Math.min(96, 85 + wave * 2.5)),
        cpuFactor: 0.58 + wave * 0.06,
      };
    case "bursty-inference":
      return {
        compute: Math.max(14, Math.min(95, 52 + wave * 32 + fast * 10)),
        vram: Math.max(55, Math.min(78, 65 + wave * 3.5)),
        cpuFactor: 0.42 + wave * 0.12,
      };
    case "idle-hoarder":
      return {
        compute: Math.max(0.5, Math.min(6.8, 2.4 + wave * 1.8)),
        vram: Math.max(14, Math.min(22, 18 + wave * 1.0)),
        cpuFactor: 0.04,
      };
    case "cpu-bottlenecked":
      return {
        compute: Math.max(20, Math.min(45, 33 + wave * 9)),
        vram: 55 + wave * 2,
        cpuFactor: 0.96 + fast * 0.025,
      };
    case "vram-heavy":
      return {
        compute: Math.max(38, Math.min(60, 48 + wave * 5.5)),
        vram: Math.max(89, Math.min(98, 93 + wave * 2)),
        cpuFactor: 0.35 + wave * 0.04,
      };
    default:
      return {
        compute: 0,
        vram: 0,
        cpuFactor: 0.88 + wave * 0.05,
      };
  }
}

export function computeClusterMetricsFromNodes(
  nodes: NodeSnapshot[],
  workloads: WorkloadItem[]
): ClusterMetrics {
  let gpuNodeCount = 0;
  let cpuOnlyNodeCount = 0;
  let totalGpuEquivalents = 0;
  let allocatedGpuEquivalents = 0;
  let weightedGpuCompute = 0;
  let weightedGpuVram = 0;

  let totalCpuCap = 0;
  let totalCpuAlloc = 0;
  let totalCpuUsed = 0;
  let totalRamCap = 0;
  let totalRamAlloc = 0;
  let totalRamUsed = 0;

  let expectedFragmentedGpus = 0;
  let strandedGpus = 0;
  let idleHoardedGpus = 0;
  let totalHourlyCostUsd = 0;

  const skuMap = new Map<string, SkuBreakdown & { utilWeightedSum: number }>();

  for (let i = 0; i < nodes.length; i++) {
    const n = nodes[i];
    totalHourlyCostUsd += n.hourlyCostUsd;
    totalCpuCap += n.cpuCapacityCores;
    totalCpuAlloc += n.cpuAllocatedCores;
    totalCpuUsed += (n.cpuUtilPct / 100) * n.cpuCapacityCores;
    totalRamCap += n.ramCapacityMiB;
    totalRamAlloc += n.ramAllocatedMiB;
    totalRamUsed += (n.ramUtilPct / 100) * n.ramCapacityMiB;

    if (n.gpuMode === "none" || n.totalGpuEquivalents <= 0) {
      cpuOnlyNodeCount++;
      continue;
    }

    gpuNodeCount++;
    totalGpuEquivalents += n.totalGpuEquivalents;
    allocatedGpuEquivalents += n.allocatedGpuEquivalents;
    weightedGpuCompute += (n.avgGpuComputeUtilPct / 100) * n.totalGpuEquivalents;
    weightedGpuVram += (n.avgGpuVramUtilPct / 100) * n.totalGpuEquivalents;

    if (n.isStrandedByCpuOrRam) {
      strandedGpus += n.freeGpuEquivalents;
    } else if (n.isFragmented) {
      expectedFragmentedGpus += n.freeGpuEquivalents * 0.72;
    }

    for (let j = 0; j < n.gpuLines.length; j++) {
      const gl = n.gpuLines[j];
      if (gl.allocated && gl.computeUtilPct < 15) {
        idleHoardedGpus += gl.gpuEquivalent;
      }
    }

    let skuEntry = skuMap.get(n.gpuProduct);
    if (!skuEntry) {
      skuEntry = {
        gpuProduct: n.gpuProduct,
        nodeCount: 0,
        totalGpus: 0,
        allocatedGpus: 0,
        freeGpus: 0,
        computeUtilPct: 0,
        fragmentedGpus: 0,
        strandedGpus: 0,
        utilWeightedSum: 0,
      };
      skuMap.set(n.gpuProduct, skuEntry);
    }
    skuEntry.nodeCount += 1;
    skuEntry.totalGpus += n.totalGpuEquivalents;
    skuEntry.allocatedGpus += n.allocatedGpuEquivalents;
    skuEntry.freeGpus += n.freeGpuEquivalents;
    skuEntry.utilWeightedSum += (n.avgGpuComputeUtilPct / 100) * n.totalGpuEquivalents;
    if (n.isFragmented) skuEntry.fragmentedGpus += n.freeGpuEquivalents;
    if (n.isStrandedByCpuOrRam) skuEntry.strandedGpus += n.freeGpuEquivalents;
  }

  const freeGpuEquivalents = Math.max(0, totalGpuEquivalents - allocatedGpuEquivalents);
  const gpuAllocationPct =
    totalGpuEquivalents > 0 ? (allocatedGpuEquivalents / totalGpuEquivalents) * 100 : 0;
  const gpuComputeUtilPct =
    totalGpuEquivalents > 0 ? (weightedGpuCompute / totalGpuEquivalents) * 100 : 0;
  const gpuVramUtilPct =
    totalGpuEquivalents > 0 ? (weightedGpuVram / totalGpuEquivalents) * 100 : 0;
  const idleAllocatedWastePct = Math.max(0, gpuAllocationPct - gpuComputeUtilPct);

  const cpuAllocationPct = totalCpuCap > 0 ? (totalCpuAlloc / totalCpuCap) * 100 : 0;
  const cpuUtilPct = totalCpuCap > 0 ? (totalCpuUsed / totalCpuCap) * 100 : 0;
  const ramAllocationPct = totalRamCap > 0 ? (totalRamAlloc / totalRamCap) * 100 : 0;
  const ramUtilPct = totalRamCap > 0 ? (totalRamUsed / totalRamCap) * 100 : 0;

  const totalUnusableFree = Math.min(
    freeGpuEquivalents,
    expectedFragmentedGpus + strandedGpus * 0.85
  );
  const fragmentationIndexPct =
    freeGpuEquivalents > 0 ? Math.min(100, (totalUnusableFree / freeGpuEquivalents) * 100) : 0;

  const effectiveGoodputScore = Math.max(
    0,
    Math.min(
      100,
      gpuComputeUtilPct * 0.72 +
        (100 - fragmentationIndexPct) * 0.16 +
        (100 - idleAllocatedWastePct) * 0.12
    )
  );

  let runningPods = 0;
  let pendingPods = 0;
  let unschedulablePods = 0;
  const unschedulableByCategory: Record<string, number> = {};

  for (let i = 0; i < workloads.length; i++) {
    const wl = workloads[i];
    runningPods += wl.runningPods;
    pendingPods += wl.pendingPods;
    unschedulablePods += wl.unschedulablePods;
    if (wl.phase === "Unschedulable" || wl.phase === "Pending") {
      if (wl.failureCategory !== "NONE") {
        unschedulableByCategory[wl.failureCategory] =
          (unschedulableByCategory[wl.failureCategory] ?? 0) + 1;
      }
    }
  }

  const skuBreakdown: SkuBreakdown[] = Array.from(skuMap.values()).map((entry) => ({
    gpuProduct: entry.gpuProduct,
    nodeCount: entry.nodeCount,
    totalGpus: Math.round(entry.totalGpus * 10) / 10,
    allocatedGpus: Math.round(entry.allocatedGpus * 10) / 10,
    freeGpus: Math.round(entry.freeGpus * 10) / 10,
    computeUtilPct:
      entry.totalGpus > 0
        ? Math.round((entry.utilWeightedSum / entry.totalGpus) * 1000) / 10
        : 0,
    fragmentedGpus: Math.round(entry.fragmentedGpus * 10) / 10,
    strandedGpus: Math.round(entry.strandedGpus * 10) / 10,
  }));

  return {
    nodeCount: nodes.length,
    gpuNodeCount,
    cpuOnlyNodeCount,
    totalGpuEquivalents: Math.round(totalGpuEquivalents * 10) / 10,
    allocatedGpuEquivalents: Math.round(allocatedGpuEquivalents * 10) / 10,
    freeGpuEquivalents: Math.round(freeGpuEquivalents * 10) / 10,
    gpuAllocationPct: Math.round(gpuAllocationPct * 10) / 10,
    gpuComputeUtilPct: Math.round(gpuComputeUtilPct * 10) / 10,
    gpuVramUtilPct: Math.round(gpuVramUtilPct * 10) / 10,
    idleAllocatedWastePct: Math.round(idleAllocatedWastePct * 10) / 10,
    cpuAllocationPct: Math.round(cpuAllocationPct * 10) / 10,
    cpuUtilPct: Math.round(cpuUtilPct * 10) / 10,
    ramAllocationPct: Math.round(ramAllocationPct * 10) / 10,
    ramUtilPct: Math.round(ramUtilPct * 10) / 10,
    expectedFragmentedGpus: Math.round(expectedFragmentedGpus * 10) / 10,
    fragmentationIndexPct: Math.round(fragmentationIndexPct * 10) / 10,
    strandedGpus: Math.round(strandedGpus * 10) / 10,
    idleHoardedGpus: Math.round(idleHoardedGpus * 10) / 10,
    effectiveGoodputScore: Math.round(effectiveGoodputScore * 10) / 10,
    totalHourlyCostUsd: Math.round(totalHourlyCostUsd * 100) / 100,
    runningPods,
    pendingPods,
    unschedulablePods,
    unschedulableByCategory,
    skuBreakdown,
  };
}

function buildOfflineNode(
  name: string,
  nodePool: NodeType,
  spine: string,
  rack: string,
  seed?: {
    index: number;
    isHotspot: boolean;
    rng: () => number;
    runningProfileChoices: string[];
  }
): NodeSnapshot {
  const populated = seed !== undefined;
  const {
    index: i,
    isHotspot,
    rng,
    runningProfileChoices,
  } = seed ?? { index: 0, isHotspot: false, rng: () => 0, runningProfileChoices: [] };

  let gpuProduct = "NVIDIA-H100-80GB";
  let gpuMode: NodeSnapshot["gpuMode"] = "whole";
  let migStrategy = "none";
  let physicalGpuCount = 8;
  let nvlinkDomainSize = 8;
  let cpuCapacityCores = 192;
  let ramCapacityMiB = 1536 * 1024;
  let hourlyCostUsd = 32.8;
  let networkTier = "infiniband-ndr";

  if (nodePool === "a100-whole") {
    gpuProduct = "NVIDIA-A100-80GB";
    physicalGpuCount = 8;
    nvlinkDomainSize = 4;
    cpuCapacityCores = 128;
    ramCapacityMiB = 1024 * 1024;
    hourlyCostUsd = 19.2;
    networkTier = "infiniband-ndr";
  } else if (nodePool === "a100-mig") {
    gpuProduct = "NVIDIA-A100-80GB";
    gpuMode = "mig";
    migStrategy = "mixed";
    physicalGpuCount = 8;
    nvlinkDomainSize = 1;
    cpuCapacityCores = 128;
    ramCapacityMiB = 1024 * 1024;
    hourlyCostUsd = 19.2;
    networkTier = "roce-400g";
  } else if (nodePool === "l40s-whole") {
    gpuProduct = "NVIDIA-L40S-48GB";
    physicalGpuCount = 4;
    nvlinkDomainSize = 2;
    cpuCapacityCores = 64;
    ramCapacityMiB = 256 * 1024;
    hourlyCostUsd = 7.6;
    networkTier = "roce-400g";
  } else if (nodePool === "l4-shared") {
    gpuProduct = "NVIDIA-L4-24GB";
    gpuMode = "time-sliced";
    physicalGpuCount = 2;
    nvlinkDomainSize = 1;
    cpuCapacityCores = 32;
    ramCapacityMiB = 128 * 1024;
    hourlyCostUsd = 2.4;
    networkTier = "eth-100g";
  } else if (nodePool === "cpu-standard") {
    gpuProduct = "NONE";
    gpuMode = "none";
    physicalGpuCount = 0;
    nvlinkDomainSize = 0;
    cpuCapacityCores = 128;
    ramCapacityMiB = 512 * 1024;
    hourlyCostUsd = 1.8;
    networkTier = "eth-100g";
  }

  const gpuLines: GpuLine[] = [];
  let podCount = 0;

  if (gpuMode === "whole") {
    // Seed realistic post-churn holes & NVLink splits
    const leaveFree = isHotspot
      ? physicalGpuCount === 8
        ? (i % 3) + 1 // 1..3 free GPUs scattered across H100/A100
        : i % 2 === 0
          ? 2 // L40S free GPUs stranded by CPU
          : 1
      : rng() < 0.35
        ? 0
        : rng() < 0.75
          ? (i % 2) + 1
          : 4;

    const nvlinkSplit =
      nodePool === "a100-whole" && (isHotspot ? i % 2 === 0 : i % 4 === 0);

    for (let g = 0; g < physicalGpuCount; g++) {
      const domainId = nvlinkDomainSize > 0 ? Math.floor(g / nvlinkDomainSize) : g;
      let allocated = populated && g < physicalGpuCount - leaveFree;
      if (populated && nvlinkSplit) {
        // 2 allocated + 2 free in island 0, 2 allocated + 2 free in island 1 -> 4 free total, 0 contiguous 4-GPU island!
        allocated = g % 4 < 2;
      }
      const utilProfile = allocated
        ? runningProfileChoices[(i + g) % runningProfileChoices.length]
        : null;
      const targets = profileTargets(utilProfile, i * 0.3 + g * 0.7, 1);
      const vramCap = gpuProduct === "NVIDIA-L40S-48GB" ? 49152 : 81920;
      const wlId = allocated ? `wl-run-${nodePool.split("-")[0]}-${(i * 3 + g) % 64}` : null;
      if (allocated && g % 2 === 0) podCount++;
      gpuLines.push({
        lineId: `gpu-${g}`,
        physicalGpuIndex: g,
        nvlinkDomainId: domainId,
        profile: "whole",
        gpuEquivalent: 1.0,
        vramCapacityMiB: vramCap,
        allocated,
        podName: wlId ? `${wlId}-0` : null,
        workloadId: wlId,
        workloadType:
          utilProfile === "idle-hoarder" ? "notebook-interactive" : "pretraining",
        utilProfile,
        computeUtilPct: allocated ? Math.round(targets.compute * 10) / 10 : 0,
        vramAllocatedMiB: allocated ? vramCap : 0,
        vramUtilPct: allocated ? Math.round(targets.vram * 10) / 10 : 0,
      });
    }
  } else if (gpuMode === "mig") {
    // 8 physical A100 GPUs: GPUs 0..3 split into 2x 3g.40gb, GPUs 4..7 split into 4x 1g.10gb (compact realistic)
    for (let g = 0; g < 8; g++) {
      const slices = g < 4 ? ["3g.40gb", "3g.40gb"] : ["2g.20gb", "2g.20gb", "1g.10gb"];
      for (let s = 0; s < slices.length; s++) {
        const prof = slices[s];
        const eq = prof === "3g.40gb" ? 0.4286 : prof === "2g.20gb" ? 0.2857 : 0.1429;
        const vramCap = prof === "3g.40gb" ? 40960 : prof === "2g.20gb" ? 20480 : 10240;
        // Exhaust 3g.40gb slices while leaving 1g.10gb slices free -> MIG_PROFILE_MISMATCH
        const allocated = populated && (prof === "3g.40gb" || rng() < 0.62);
        const utilProfile = allocated
          ? runningProfileChoices[(i + g + s) % runningProfileChoices.length]
          : null;
        const targets = profileTargets(utilProfile, i * 0.2 + s, 1);
        const wlId = allocated ? `wl-mig-srv-${(i + s) % 40}` : null;
        if (allocated) podCount++;
        gpuLines.push({
          lineId: `gpu-${g}/mig-${s}`,
          physicalGpuIndex: g,
          nvlinkDomainId: g,
          profile: prof,
          gpuEquivalent: eq,
          vramCapacityMiB: vramCap,
          allocated,
          podName: wlId ? `${wlId}-${s}` : null,
          workloadId: wlId,
          workloadType: "inference-realtime",
          utilProfile,
          computeUtilPct: allocated ? Math.round(targets.compute * 10) / 10 : 0,
          vramAllocatedMiB: allocated ? vramCap : 0,
          vramUtilPct: allocated ? Math.round(targets.vram * 10) / 10 : 0,
        });
      }
    }
  } else if (gpuMode === "time-sliced") {
    for (let g = 0; g < 2; g++) {
      for (let s = 0; s < 4; s++) {
        const allocated = populated && rng() < 0.72;
        const utilProfile = allocated
          ? s % 2 === 0
            ? "bursty-inference"
            : "idle-hoarder"
          : null;
        const targets = profileTargets(utilProfile, i * 0.4 + s, 1);
        const wlId = allocated ? `wl-nb-shared-${(i + s) % 35}` : null;
        if (allocated) podCount++;
        gpuLines.push({
          lineId: `gpu-${g}/slice-${s}`,
          physicalGpuIndex: g,
          nvlinkDomainId: g,
          profile: "shared-1/4",
          gpuEquivalent: 0.25,
          vramCapacityMiB: 6144,
          allocated,
          podName: wlId ? `${wlId}-0` : null,
          workloadId: wlId,
          workloadType: "notebook-interactive",
          utilProfile,
          computeUtilPct: allocated ? Math.round(targets.compute * 10) / 10 : 0,
          vramAllocatedMiB: allocated ? 6144 : 0,
          vramUtilPct: allocated ? Math.round(targets.vram * 10) / 10 : 0,
        });
      }
    }
  }

  let totalGpuEquivalents = 0;
  let allocatedGpuEquivalents = 0;
  let freeWholeGpus = 0;
  let weightedCompute = 0;
  let weightedVram = 0;
  let idleHoardedCount = 0;

  for (let j = 0; j < gpuLines.length; j++) {
    const gl = gpuLines[j];
    totalGpuEquivalents += gl.gpuEquivalent;
    if (gl.allocated) {
      allocatedGpuEquivalents += gl.gpuEquivalent;
      weightedCompute += gl.computeUtilPct * gl.gpuEquivalent;
      weightedVram += gl.vramUtilPct * gl.gpuEquivalent;
      if (gl.computeUtilPct < 15) idleHoardedCount++;
    } else if (gl.profile === "whole") {
      freeWholeGpus += 1;
    }
  }

  const freeGpuEquivalents = Math.max(0, totalGpuEquivalents - allocatedGpuEquivalents);

  // Simulate CPU/RAM stranding on a subset of L40S and H100 nodes
  const strandedHost =
    populated &&
    freeGpuEquivalents >= 1 &&
    ((nodePool === "l40s-whole" && (isHotspot ? i % 2 === 0 : i % 3 === 0)) ||
      (nodePool === "h100-whole" && i % 11 === 0));

  const allocRatio = !populated
    ? 0
    : gpuMode === "none"
      ? 0.78
      : strandedHost
        ? 0.97
        : Math.min(
            0.92,
            0.22 +
              (totalGpuEquivalents > 0
                ? (allocatedGpuEquivalents / totalGpuEquivalents) * 0.62
                : 0.5)
          );

  const cpuAllocatedCores = Math.min(
    cpuCapacityCores,
    strandedHost
      ? cpuCapacityCores - 2
      : Math.round(cpuCapacityCores * allocRatio)
  );
  const ramAllocatedMiB = Math.min(
    ramCapacityMiB,
    strandedHost && i % 4 === 0
      ? ramCapacityMiB - 8 * 1024
      : Math.round(ramCapacityMiB * (allocRatio * 0.94))
  );

  const cpuUtilPct =
    Math.round(
      Math.min(
        99,
        (cpuAllocatedCores / cpuCapacityCores) * (strandedHost ? 95 : 74)
      ) * 10
    ) / 10;
  const ramUtilPct =
    Math.round(
      Math.min(
        98,
        (ramAllocatedMiB / ramCapacityMiB) * (strandedHost ? 91 : 79)
      ) * 10
    ) / 10;

  const freeCpu = cpuCapacityCores - cpuAllocatedCores;
  const freeRam = ramCapacityMiB - ramAllocatedMiB;
  const isStrandedByCpuOrRam =
    freeGpuEquivalents > 0 && (freeCpu < 4 || freeRam < 16 * 1024);
  const isFragmented =
    !isStrandedByCpuOrRam &&
    gpuMode === "whole" &&
    freeWholeGpus > 0 &&
    freeWholeGpus < physicalGpuCount &&
    freeWholeGpus <= 4;

  if (populated && gpuMode === "none") {
    podCount = 6;
  }

  return {
    name,
    simulatorManaged: true,
    spine,
    rack,
    zone: "us-sim-1a",
    nodePool,
    networkTier,
    gpuProduct,
    gpuMode,
    migStrategy,
    physicalGpuCount,
    nvlinkDomainSize,
    hourlyCostUsd,
    ready: true,
    cpuCapacityCores,
    cpuAllocatedCores,
    cpuUtilPct,
    ramCapacityMiB,
    ramAllocatedMiB,
    ramUtilPct,
    gpuLines,
    totalGpuEquivalents: Math.round(totalGpuEquivalents * 100) / 100,
    allocatedGpuEquivalents: Math.round(allocatedGpuEquivalents * 100) / 100,
    freeGpuEquivalents: Math.round(freeGpuEquivalents * 100) / 100,
    freeWholeGpus,
    avgGpuComputeUtilPct:
      totalGpuEquivalents > 0
        ? Math.round((weightedCompute / totalGpuEquivalents) * 10) / 10
        : 0,
    avgGpuVramUtilPct:
      totalGpuEquivalents > 0
        ? Math.round((weightedVram / totalGpuEquivalents) * 10) / 10
        : 0,
    isFragmented,
    isStrandedByCpuOrRam,
    isIdleHoarded: idleHoardedCount > 0,
    podCount: populated ? Math.max(1, podCount) : 0,
  };
}

export function createOfflineNode(name: string, type: NodeType): NodeSnapshot {
  return buildOfflineNode(name, type, "spine-00", "rack-s00-r00");
}

function updateOfflineNode(
  node: NodeSnapshot,
  gpuLines: GpuLine[],
  cpuDelta: number,
  ramDelta: number,
  podDelta: number
): NodeSnapshot {
  const allocated = gpuLines.filter((line) => line.allocated);
  const allocatedGpuEquivalents = allocated.reduce((sum, line) => sum + line.gpuEquivalent, 0);
  const freeGpuEquivalents = roundGpu(node.totalGpuEquivalents - allocatedGpuEquivalents);
  const freeWholeGpus = gpuLines.filter((line) => !line.allocated && line.profile === "whole").length;
  const cpuAllocatedCores = Math.max(0, node.cpuAllocatedCores + cpuDelta);
  const ramAllocatedMiB = Math.max(0, node.ramAllocatedMiB + ramDelta);
  const isStrandedByCpuOrRam = freeGpuEquivalents > 0 &&
    (node.cpuCapacityCores - cpuAllocatedCores < 4 || node.ramCapacityMiB - ramAllocatedMiB < 16 * 1024);
  const capacity = node.totalGpuEquivalents || 1;
  return {
    ...node,
    gpuLines,
    allocatedGpuEquivalents: roundGpu(allocatedGpuEquivalents),
    freeGpuEquivalents: Math.max(0, freeGpuEquivalents),
    freeWholeGpus,
    cpuAllocatedCores,
    ramAllocatedMiB,
    cpuUtilPct: roundGpu(74 * cpuAllocatedCores / Math.max(1, node.cpuCapacityCores)),
    ramUtilPct: roundGpu(79 * ramAllocatedMiB / Math.max(1, node.ramCapacityMiB)),
    avgGpuComputeUtilPct: roundGpu(allocated.reduce((sum, line) => sum + line.gpuEquivalent * line.computeUtilPct, 0) / capacity),
    avgGpuVramUtilPct: roundGpu(allocated.reduce((sum, line) => sum + line.gpuEquivalent * line.vramUtilPct, 0) / capacity),
    isIdleHoarded: allocated.some((line) => line.computeUtilPct < 15),
    isFragmented: !isStrandedByCpuOrRam && freeWholeGpus > 0 &&
      freeWholeGpus < node.physicalGpuCount && freeWholeGpus <= 4,
    isStrandedByCpuOrRam,
    podCount: Math.max(0, node.podCount + podDelta),
  };
}

export function evictOfflineWorkload(nodes: NodeSnapshot[], workload: WorkloadItem): NodeSnapshot[] {
  return nodes.map((node) => {
    const podNames = new Set(workload.pods.filter((pod) => pod.nodeName === node.name).map((pod) => pod.name));
    const released = node.gpuLines.filter((line) => line.workloadId === workload.workloadId);
    for (const line of released) if (line.podName) podNames.add(line.podName);
    if (!podNames.size && !released.length) return node;

    const gpuLines = node.gpuLines.map((line) => line.workloadId === workload.workloadId
      ? {
          ...line, allocated: false, podName: null, workloadId: null, workloadType: null,
          utilProfile: null, computeUtilPct: 0, vramAllocatedMiB: 0, vramUtilPct: 0,
        }
      : line);
    return updateOfflineNode(node, gpuLines, -podNames.size * workload.perPodCpuCores,
      -podNames.size * workload.perPodRamMiB, -podNames.size);
  });
}

function placeOfflinePod(node: NodeSnapshot, workload: WorkloadItem, podName: string): NodeSnapshot {
  const profile = workload.gpuResourceName === "nvidia.com/gpu.shared" ? "shared-1/4"
    : workload.gpuResourceName.replace("nvidia.com/mig-", "");
  const free = node.gpuLines.filter((line) => !line.allocated &&
    line.profile === (profile === "nvidia.com/gpu" ? "whole" : profile));
  const domain = free.find((candidate) => free.filter((line) => line.nvlinkDomainId === candidate.nvlinkDomainId)
    .length >= workload.perPodGpuRequest)?.nvlinkDomainId;
  const matchingLines = workload.nvlinkContiguous ? free.filter((line) => line.nvlinkDomainId === domain) : free;
  const selected = new Set(matchingLines.slice(0, workload.perPodGpuRequest));
  const targets = profileTargets(workload.utilProfile, 0, 1);
  const gpuLines = node.gpuLines.map((line) => selected.has(line) ? {
    ...line,
    allocated: true,
    podName,
    workloadId: workload.workloadId,
    workloadType: workload.workloadType,
    utilProfile: workload.utilProfile,
    computeUtilPct: targets.compute,
    vramAllocatedMiB: line.vramCapacityMiB,
    vramUtilPct: targets.vram,
  } : line);
  return updateOfflineNode(node, gpuLines, workload.perPodCpuCores, workload.perPodRamMiB, 1);
}

export function reconcileOfflineGangs(
  nodes: NodeSnapshot[],
  workloads: WorkloadItem[],
  scoringProfile: ScoringProfileId
): { nodes: NodeSnapshot[]; workloads: WorkloadItem[] } {
  const updatedNodes = new Map(nodes.map((node) => [node.name, node]));
  const updatedWorkloads = new Map<string, WorkloadItem>();
  const priority = ["critical", "high", "normal", "spot-opportunistic"];
  const pending = workloads.filter((workload) => workload.isGang && workload.phase !== "Running" &&
    (workload.admissionStatus === "QuotaQueued" || workload.admissionStatus === "GangWaiting" ||
      workload.schedulerStrategy === "raw")).sort((a, b) =>
    priority.indexOf(a.priorityClass) - priority.indexOf(b.priorityClass) ||
    a.createdAtEpochMs - b.createdAtEpochMs);

  for (const workload of pending) {
    const count = workload.totalPods - workload.runningPods;
    const raw = workload.schedulerStrategy === "raw";
    const fittingNodes = evaluateOfflineWorkloadDiagnosis([...updatedNodes.values()], workload)
      .nodeEvaluations.filter((evaluation) => evaluation.fit);
    const candidates = new Map<string, NodeSnapshot[]>();
    for (const evaluation of fittingNodes) {
      const domain = workload.requiredRackTopology ? evaluation.rack : "";
      const group = candidates.get(domain) ?? [];
      const node = updatedNodes.get(evaluation.nodeName);
      if (node) group.push(node);
      candidates.set(domain, group);
    }

    for (const group of candidates.values()) {
      const placed = new Map<string, NodeSnapshot>();
      const pods: WorkloadItem["pods"] = [];
      for (let index = 0; index < count; index++) {
        group.sort((a, b) => {
          const difference = a.allocatedGpuEquivalents - b.allocatedGpuEquivalents;
          return scoringProfile === "spread" ? difference : -difference;
        });
        const candidate = group[0];
        if (!candidate) break;
        const name = `${workload.workloadId}-${workload.runningPods + index}`;
        const node = placeOfflinePod(candidate, workload, name);
        placed.set(node.name, node);
        pods.push({ name, phase: "Running", nodeName: node.name, schedulerMessage: null });
        if (evaluateOfflineWorkloadDiagnosis([node], workload).fitNodeCount) group[0] = node;
        else group.shift();
      }

      if (!pods.length || (!raw && pods.length !== count)) continue;
      for (const [name, node] of placed) updatedNodes.set(name, node);
      const allRunning = pods.length === count;
      updatedWorkloads.set(workload.workloadId, {
        ...workload,
        phase: allRunning ? "Running" : "Unschedulable",
        failureCategory: allRunning ? "NONE" : "INSUFFICIENT_TOTAL_GPU",
        schedulerMessage: allRunning ? null : "Some replicas are running. The remaining replicas need more capacity.",
        admissionStatus: raw ? null : workload.schedulerStrategy === "kueue" ? "Admitted" : "GangScheduled",
        runningPods: workload.runningPods + pods.length,
        pendingPods: 0,
        unschedulablePods: count - pods.length,
        pods: [...workload.pods.filter((pod) => pod.phase === "Running"), ...pods],
      });
      break;
    }
  }

  return {
    nodes: [...updatedNodes.values()],
    workloads: workloads.map((workload) => updatedWorkloads.get(workload.workloadId) ?? workload),
  };
}

export function generateOfflineSnapshot(
  presetId: string,
  activeStrategy: SchedulingStrategyId = "kueue",
  scoringProfile: ScoringProfileId = "spread"
): ClusterSnapshot {
  const nowMs = Date.now();
  if (presetId === "empty") {
    return {
      seq: 1,
      timestampMs: nowMs,
      clusterConnected: false,
      activePreset: presetId,
      activeStrategy,
      scoringProfile,
      strategies: OFFLINE_STRATEGIES,
      seedingInProgress: false,
      metrics: computeClusterMetricsFromNodes([], []),
      nodes: [],
      workloads: [],
      queues: summarizeOfflineQueues([], [], activeStrategy),
    };
  }
  const isHotspot = presetId === "fragmented-hotspot";
  const nodeCount =
    presetId === "stress-5000" ? 5000 : presetId === "stress-2500" ? 2500 : 500;
  const spineCount =
    presetId === "stress-5000" ? 10 : presetId === "stress-2500" ? 8 : 4;
  const racksPerSpine =
    presetId === "stress-5000" ? 13 : presetId === "stress-2500" ? 8 : 5;

  const rng = mulberry32(
    presetId.split("").reduce((acc, ch) => acc * 31 + ch.charCodeAt(0), 1337)
  );

  const nodes: NodeSnapshot[] = [];
  const runningProfileChoices = isHotspot
    ? [
        "idle-hoarder",
        "idle-hoarder",
        "compute-bound",
        "bursty-inference",
        "cpu-bottlenecked",
        "vram-heavy",
      ]
    : [
        "compute-bound",
        "compute-bound",
        "bursty-inference",
        "vram-heavy",
        "cpu-bottlenecked",
        "idle-hoarder",
      ];

  for (let i = 0; i < nodeCount; i++) {
    const spineIdx = Math.floor((i / nodeCount) * spineCount);
    const localIdx = i - Math.floor((spineIdx * nodeCount) / spineCount);
    const nodesPerSpine = Math.ceil(nodeCount / spineCount);
    const rackLocalIdx = Math.min(
      racksPerSpine - 1,
      Math.floor((localIdx / nodesPerSpine) * racksPerSpine)
    );

    const spine = `spine-${String(spineIdx).padStart(2, "0")}`;
    const rack = `rack-s${String(spineIdx).padStart(2, "0")}-r${String(rackLocalIdx).padStart(2, "0")}`;

    const ratio = (i % 50) / 50;
    let nodePool: NodeType = "h100-whole";
    if (ratio < 0.24) nodePool = "h100-whole";
    else if (ratio < 0.44) nodePool = "a100-whole";
    else if (ratio < 0.6) nodePool = "a100-mig";
    else if (ratio < 0.76) nodePool = "l40s-whole";
    else if (ratio < 0.88) nodePool = "l4-shared";
    else nodePool = "cpu-standard";

    const name = `kwok-${nodePool.split("-")[0]}-${String(i).padStart(4, "0")}`;
    nodes.push(buildOfflineNode(name, nodePool, spine, rack, {
      index: i,
      isHotspot,
      rng,
      runningProfileChoices,
    }));
  }

  nodes.sort(
    (a, b) =>
      a.spine.localeCompare(b.spine) ||
      a.rack.localeCompare(b.rack) ||
      a.name.localeCompare(b.name)
  );

  const examples: OfflineWorkload[] = [
    {
      workloadId: "wl-train-llama3-405b-01",
      workloadType: "pretraining",
      priorityClass: "critical",
      utilProfile: "compute-bound",
      phase: "Unschedulable",
      failureCategory: "FRAGMENTED_GPU",
      schedulerMessage: `0/${nodeCount} nodes are available: ${Math.round(nodeCount * 0.24)} Insufficient nvidia.com/gpu (1-3 free per H100 host, needs 8), ${Math.round(nodeCount * 0.76)} node(s) didn't match Pod's node affinity/selector.`,
      isGang: true,
      gangId: "gang-llama3-405b",
      totalPods: 4,
      runningPods: 0,
      pendingPods: 0,
      unschedulablePods: 4,
      perPodGpuRequest: 8,
      gpuResourceName: "nvidia.com/gpu",
      targetGpuSku: "NVIDIA-H100-80GB",
      nvlinkContiguous: true,
      requiredSpine: null,
      requiredRackTopology: false,
      perPodCpuCores: 96,
      perPodRamMiB: 768 * 1024,
      createdAtEpochMs: nowMs - 492_000,
      pods: [
        {
          name: "wl-train-llama3-405b-01-0",
          phase: "Unschedulable",
          nodeName: null,
          schedulerMessage: "0/500 nodes are available: Insufficient nvidia.com/gpu.",
        },
      ],
    },
    {
      workloadId: "wl-finetune-qwen72b-nvl4",
      workloadType: "finetuning",
      priorityClass: "high",
      utilProfile: "compute-bound",
      phase: "Unschedulable",
      failureCategory: "NVLINK_DOMAIN_SPLIT",
      schedulerMessage: `0/${nodeCount} nodes are available: A100 hosts have 4 free GPUs split 2+2 across dual NVLink islands; kube-sim.io/free-nvlink4-island=true not satisfied.`,
      isGang: false,
      gangId: null,
      totalPods: 2,
      runningPods: 0,
      pendingPods: 0,
      unschedulablePods: 2,
      perPodGpuRequest: 4,
      gpuResourceName: "nvidia.com/gpu",
      targetGpuSku: "NVIDIA-A100-80GB",
      nvlinkContiguous: true,
      requiredSpine: null,
      requiredRackTopology: false,
      perPodCpuCores: 48,
      perPodRamMiB: 320 * 1024,
      createdAtEpochMs: nowMs - 318_000,
      pods: [
        {
          name: "wl-finetune-qwen72b-nvl4-0",
          phase: "Unschedulable",
          nodeName: null,
          schedulerMessage:
            "0/500 nodes are available: node(s) didn't match Pod's node affinity/selector (free-nvlink4-island).",
        },
      ],
    },
    {
      workloadId: "wl-infer-vllm-l40s-batch",
      workloadType: "inference-batch",
      priorityClass: "high",
      utilProfile: "cpu-bottlenecked",
      phase: "Unschedulable",
      failureCategory: "STRANDED_BY_CPU",
      schedulerMessage: `0/${nodeCount} nodes are available: matching L40S nodes have >=2 free GPUs, but Insufficient cpu (only 2 free vCPU due to CPU ETL co-tenants; pod requests 24 vCPU).`,
      isGang: false,
      gangId: null,
      totalPods: 3,
      runningPods: 0,
      pendingPods: 0,
      unschedulablePods: 3,
      perPodGpuRequest: 2,
      gpuResourceName: "nvidia.com/gpu",
      targetGpuSku: "NVIDIA-L40S-48GB",
      nvlinkContiguous: false,
      requiredSpine: null,
      requiredRackTopology: false,
      perPodCpuCores: 24,
      perPodRamMiB: 64 * 1024,
      createdAtEpochMs: nowMs - 245_000,
      pods: [
        {
          name: "wl-infer-vllm-l40s-batch-0",
          phase: "Unschedulable",
          nodeName: null,
          schedulerMessage: "0/500 nodes are available: Insufficient cpu.",
        },
      ],
    },
    {
      workloadId: "wl-serve-embed-mig-3g40gb",
      workloadType: "inference-realtime",
      priorityClass: "normal",
      utilProfile: "bursty-inference",
      phase: "Unschedulable",
      failureCategory: "MIG_PROFILE_MISMATCH",
      schedulerMessage: `0/${nodeCount} nodes are available: Insufficient nvidia.com/mig-3g.40gb (free 1g.10gb & 2g.20gb slices exist on a100-mig pool, zero 3g.40gb free).`,
      isGang: false,
      gangId: null,
      totalPods: 4,
      runningPods: 0,
      pendingPods: 0,
      unschedulablePods: 4,
      perPodGpuRequest: 1,
      gpuResourceName: "nvidia.com/mig-3g.40gb",
      targetGpuSku: "NVIDIA-A100-80GB",
      nvlinkContiguous: false,
      requiredSpine: null,
      requiredRackTopology: false,
      perPodCpuCores: 12,
      perPodRamMiB: 48 * 1024,
      createdAtEpochMs: nowMs - 185_000,
      pods: [
        {
          name: "wl-serve-embed-mig-3g40gb-0",
          phase: "Unschedulable",
          nodeName: null,
          schedulerMessage:
            "0/500 nodes are available: Insufficient nvidia.com/mig-3g.40gb.",
        },
      ],
    },
    {
      workloadId: "wl-rlhf-rack-locked-02",
      workloadType: "pretraining",
      priorityClass: "high",
      utilProfile: "compute-bound",
      phase: "Unschedulable",
      failureCategory: "TOPOLOGY_RACK_MISMATCH",
      schedulerMessage: `0/${nodeCount} nodes are available: single-rack podAffinity in spine-00 cannot co-locate 6× 4-GPU H100 replicas in one rack.`,
      isGang: true,
      gangId: "gang-rlhf-rack-02",
      totalPods: 6,
      runningPods: 2,
      pendingPods: 0,
      unschedulablePods: 4,
      perPodGpuRequest: 4,
      gpuResourceName: "nvidia.com/gpu",
      targetGpuSku: "NVIDIA-H100-80GB",
      nvlinkContiguous: true,
      requiredSpine: "spine-00",
      requiredRackTopology: true,
      perPodCpuCores: 48,
      perPodRamMiB: 384 * 1024,
      createdAtEpochMs: nowMs - 140_000,
      pods: [],
    },
    {
      workloadId: "wl-gang-moe-64gpu-quorum",
      workloadType: "pretraining",
      priorityClass: "critical",
      utilProfile: "compute-bound",
      phase: "Pending",
      failureCategory: "GANG_QUORUM_WAIT",
      schedulerMessage: null,
      isGang: true,
      gangId: "gang-moe-64gpu",
      totalPods: 8,
      runningPods: 0,
      pendingPods: 8,
      unschedulablePods: 0,
      perPodGpuRequest: 8,
      gpuResourceName: "nvidia.com/gpu",
      targetGpuSku: "NVIDIA-H100-80GB",
      nvlinkContiguous: true,
      requiredSpine: null,
      requiredRackTopology: false,
      perPodCpuCores: 128,
      perPodRamMiB: 1024 * 1024,
      createdAtEpochMs: nowMs - 210_000,
      pods: [],
    },
    {
      workloadId: "wl-gang-multimodal-32gpu",
      workloadType: "finetuning",
      priorityClass: "high",
      utilProfile: "vram-heavy",
      phase: "Pending",
      failureCategory: "GANG_QUORUM_WAIT",
      schedulerMessage: null,
      isGang: true,
      gangId: "gang-multimodal-32gpu",
      totalPods: 8,
      runningPods: 0,
      pendingPods: 8,
      unschedulablePods: 0,
      perPodGpuRequest: 4,
      gpuResourceName: "nvidia.com/gpu",
      targetGpuSku: "NVIDIA-A100-80GB",
      nvlinkContiguous: true,
      requiredSpine: null,
      requiredRackTopology: false,
      perPodCpuCores: 48,
      perPodRamMiB: 384 * 1024,
      createdAtEpochMs: nowMs - 95_000,
      pods: [],
    },
    {
      workloadId: "wl-run-h100-0",
      workloadType: "pretraining",
      priorityClass: "critical",
      utilProfile: "compute-bound",
      phase: "Running",
      failureCategory: "NONE",
      schedulerMessage: null,
      isGang: true,
      gangId: "gang-foundation-run-0",
      totalPods: 16,
      runningPods: 16,
      pendingPods: 0,
      unschedulablePods: 0,
      perPodGpuRequest: 8,
      gpuResourceName: "nvidia.com/gpu",
      targetGpuSku: "NVIDIA-H100-80GB",
      nvlinkContiguous: true,
      requiredSpine: null,
      requiredRackTopology: false,
      perPodCpuCores: 96,
      perPodRamMiB: 768 * 1024,
      createdAtEpochMs: nowMs - 3_600_000,
      pods: [],
    },
    {
      workloadId: "wl-nb-shared-1",
      workloadType: "notebook-interactive",
      priorityClass: "normal",
      utilProfile: "idle-hoarder",
      phase: "Running",
      failureCategory: "NONE",
      schedulerMessage: null,
      isGang: false,
      gangId: null,
      totalPods: 24,
      runningPods: 24,
      pendingPods: 0,
      unschedulablePods: 0,
      perPodGpuRequest: 1,
      gpuResourceName: "nvidia.com/gpu.shared",
      targetGpuSku: "NVIDIA-L4-24GB",
      nvlinkContiguous: false,
      requiredSpine: null,
      requiredRackTopology: false,
      perPodCpuCores: 4,
      perPodRamMiB: 16 * 1024,
      createdAtEpochMs: nowMs - 7_200_000,
      pods: [],
    },
  ];

  const workloads = examples.map((workload) => describeOfflineWorkload(workload, activeStrategy));
  const metrics = computeClusterMetricsFromNodes(nodes, workloads);

  return {
    seq: 1,
    timestampMs: nowMs,
    clusterConnected: false,
    activePreset: presetId,
    activeStrategy,
    scoringProfile,
    strategies: OFFLINE_STRATEGIES,
    seedingInProgress: false,
    metrics,
    nodes,
    workloads,
    queues: summarizeOfflineQueues(nodes, workloads, activeStrategy),
  };
}

export function stepOfflineTick(
  nodes: NodeSnapshot[],
  tickCount: number
): NodeUtilTuple[] {
  const tuples: NodeUtilTuple[] = new Array(nodes.length);
  for (let i = 0; i < nodes.length; i++) {
    const n = nodes[i];
    const wave = Math.sin(tickCount * 0.4 + i * 0.19);
    const baseCpu =
      n.cpuCapacityCores > 0
        ? (n.cpuAllocatedCores / n.cpuCapacityCores) *
          (n.isStrandedByCpuOrRam ? 94 : 72)
        : 0;
    const cpuUtil = Math.round(Math.max(1, Math.min(99, baseCpu + wave * 3.2)) * 10) / 10;

    const baseRam =
      n.ramCapacityMiB > 0
        ? (n.ramAllocatedMiB / n.ramCapacityMiB) *
          (n.isStrandedByCpuOrRam ? 90 : 78)
        : 0;
    const ramUtil = Math.round(Math.max(2, Math.min(98, baseRam + wave * 1.1)) * 10) / 10;

    const compPcts: number[] = new Array(n.gpuLines.length);
    const vramPcts: number[] = new Array(n.gpuLines.length);
    for (let g = 0; g < n.gpuLines.length; g++) {
      const gl = n.gpuLines[g];
      if (!gl.allocated) {
        compPcts[g] = 0;
        vramPcts[g] = 0;
      } else {
        const t = profileTargets(gl.utilProfile, i * 0.31 + g * 0.67, tickCount);
        compPcts[g] = Math.round(t.compute * 10) / 10;
        vramPcts[g] = Math.round(t.vram * 10) / 10;
      }
    }
    tuples[i] = [n.name, cpuUtil, ramUtil, compPcts, vramPcts];
  }
  return tuples;
}

export function evaluateOfflineWorkloadDiagnosis(
  nodes: NodeSnapshot[],
  workload: WorkloadItem
): WorkloadDiagnosis {
  const rejectedByCode: Record<string, number> = {};
  let fitNodeCount = 0;
  const nodeEvaluations: NodeFitEvaluation[] = new Array(nodes.length);

  const wantsMig = workload.gpuResourceName.startsWith("nvidia.com/mig-");
  const migProf = wantsMig ? workload.gpuResourceName.replace("nvidia.com/mig-", "") : "";
  const wantsShared = workload.gpuResourceName === "nvidia.com/gpu.shared";
  const wantsGpu = workload.perPodGpuRequest > 0;

  for (let i = 0; i < nodes.length; i++) {
    const n = nodes[i];
    let code: NodeFitCode = "FIT";
    let detail = wantsGpu
      ? "Node satisfies GPU, NVLink, CPU, and RAM requirements."
      : "Node satisfies CPU and RAM requirements.";

    if (wantsGpu && (n.gpuMode === "none" || n.physicalGpuCount === 0)) {
      code = "CPU_ONLY_NODE";
      detail = "CPU-only host (no physical GPUs).";
    } else if (workload.targetGpuSku && n.gpuProduct !== workload.targetGpuSku) {
      code = "WRONG_GPU_SKU";
      detail = `Has ${n.gpuProduct.replace("NVIDIA-", "")}, workload requires ${workload.targetGpuSku.replace("NVIDIA-", "")}.`;
    } else if (workload.requiredSpine && n.spine !== workload.requiredSpine) {
      code = "TOPOLOGY_MISMATCH";
      detail = `In ${n.spine}, affinity requires ${workload.requiredSpine}.`;
    } else if (!wantsGpu && n.physicalGpuCount > 0) {
      code = "UNTOLERATED_TAINT";
      detail = "Untolerated node taint (nvidia.com/gpu=present:NoSchedule)";
    } else if (wantsMig && n.gpuMode !== "mig") {
      code = "MIG_MODE_MISMATCH";
      detail = `Node is in '${n.gpuMode}' mode; requires MIG slice ${migProf}.`;
    } else if (wantsGpu && !wantsMig && !wantsShared && n.gpuMode !== "whole") {
      code = "MIG_MODE_MISMATCH";
      detail = `Node partitioned as '${n.gpuMode}'; workload requests whole GPUs.`;
    } else {
      // Check matching free GPU units
      let matchingFree = 0;
      const domainFree = new Map<number, number>();
      for (let g = 0; g < n.gpuLines.length; g++) {
        const gl = n.gpuLines[g];
        if (gl.allocated) continue;
        if (wantsMig && gl.profile === migProf) matchingFree++;
        else if (wantsShared && gl.profile.startsWith("shared")) matchingFree++;
        else if (!wantsMig && !wantsShared && gl.profile === "whole") {
          matchingFree++;
          domainFree.set(
            gl.nvlinkDomainId,
            (domainFree.get(gl.nvlinkDomainId) ?? 0) + 1
          );
        }
      }

      if (matchingFree < workload.perPodGpuRequest) {
        code = wantsMig ? "MIG_MODE_MISMATCH" : "INSUFFICIENT_FREE_GPU";
        detail = wantsMig
          ? `0/${workload.perPodGpuRequest} free ${migProf} slices on node.`
          : `Only ${matchingFree}/${n.physicalGpuCount} free GPUs (pod needs ${workload.perPodGpuRequest}).`;
      } else if (workload.nvlinkContiguous && workload.perPodGpuRequest > 1) {
        let maxIslandFree = 0;
        domainFree.forEach((cnt) => {
          if (cnt > maxIslandFree) maxIslandFree = cnt;
        });
        if (maxIslandFree < workload.perPodGpuRequest) {
          code = "NVLINK_DOMAIN_SPLIT";
          detail = `${matchingFree} free GPUs split across NVLink islands (max ${maxIslandFree} contiguous, needs ${workload.perPodGpuRequest}).`;
        }
      }

      if (code === "FIT") {
        const freeCpu = n.cpuCapacityCores - n.cpuAllocatedCores;
        const freeRam = n.ramCapacityMiB - n.ramAllocatedMiB;
        if (freeCpu < workload.perPodCpuCores) {
          code = "STRANDED_BY_CPU";
          detail = wantsGpu
            ? `${matchingFree} free GPUs stranded: only ${freeCpu}c free vCPU (pod needs ${workload.perPodCpuCores}c).`
            : `Only ${freeCpu}c free vCPU (pod needs ${workload.perPodCpuCores}c).`;
        } else if (freeRam < workload.perPodRamMiB) {
          code = "STRANDED_BY_RAM";
          const capacity = `${Math.round(freeRam / 1024)}Gi free RAM (pod needs ${Math.round(workload.perPodRamMiB / 1024)}Gi).`;
          detail = wantsGpu ? `${matchingFree} free GPUs stranded: only ${capacity}` : `Only ${capacity}`;
        }
      }
    }

    const fit = code === "FIT";
    if (fit) {
      fitNodeCount++;
    } else {
      rejectedByCode[code] = (rejectedByCode[code] ?? 0) + 1;
    }

    nodeEvaluations[i] = {
      nodeName: n.name,
      spine: n.spine,
      rack: n.rack,
      fit,
      code,
      detail,
    };
  }

  const categoryLabel: Record<FailureCategory, string> = {
    NONE: "Workload is actively running.",
    FRAGMENTED_GPU: `Cluster free GPUs are scattered in 1–3 GPU holes; ${fitNodeCount} hosts satisfy ${workload.perPodGpuRequest}× whole GPUs.`,
    NVLINK_DOMAIN_SPLIT: `Matching hosts have free GPUs split across separate NVLink islands rather than a single ${workload.perPodGpuRequest}-GPU domain.`,
    STRANDED_BY_CPU: `GPU slots are free on matching hosts, but host vCPU exhaustion blocks scheduling (${workload.perPodCpuCores} vCPU requested).`,
    STRANDED_BY_RAM: `GPU slots are free on matching hosts, but host RAM exhaustion blocks scheduling.`,
    MIG_PROFILE_MISMATCH: `Zero free ${migProf || "MIG"} slices available despite free slices in other MIG profiles.`,
    TOPOLOGY_RACK_MISMATCH: `Single-rack / spine affinity (${workload.requiredSpine ?? "rack-locked"}) cannot co-locate all ${workload.totalPods} replicas.`,
    UNTOLERATED_TAINT: "Node taints block placement on otherwise eligible nodes.",
    INSUFFICIENT_TOTAL_GPU: `Cluster-wide free capacity on target SKU is below total request.`,
    GANG_QUORUM_WAIT: `The PodGroup is waiting for its full gang (${fitNodeCount}/${workload.totalPods} candidate hosts currently fit).`,
    SCHEDULER_QUEUE: `Queued for scheduler evaluation (${fitNodeCount} candidate hosts fit).`,
    QUOTA_QUEUED: `Queued in Kueue ClusterQueue awaiting nominal/cohort quota or TAS topology block.`,
    PREEMPTED: `Workload was preempted to reclaim cohort/priority quota.`,
  };

  return {
    workloadId: workload.workloadId,
    failureCategory: workload.failureCategory,
    headline: categoryLabel[workload.failureCategory] ?? "Per-node scheduling fit analysis",
    fitNodeCount,
    rejectedByCode,
    nodeEvaluations,
  };
}
