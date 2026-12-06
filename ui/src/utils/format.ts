import type {
  ControllerKind,
  FailureCategory,
  GpuMode,
  NodeFitCode,
  NodeSnapshot,
  SchedulingStrategyId,
  ScoringProfileId,
  WorkloadItem,
} from "../types/cluster";

export function shortSkuLabel(gpuProduct: string): string {
  switch (gpuProduct) {
    case "NVIDIA-H100-80GB":
      return "H100-80GB";
    case "NVIDIA-A100-80GB":
      return "A100-80GB";
    case "NVIDIA-L40S-48GB":
      return "L40S-48GB";
    case "NVIDIA-L4-24GB":
      return "L4-24GB";
    case "NONE":
    case "":
      return "CPU-ONLY";
    default:
      return gpuProduct.replace(/^NVIDIA-/, "");
  }
}

export function skuBadgeClasses(gpuProduct: string, gpuMode?: GpuMode): string {
  if (gpuProduct === "NVIDIA-H100-80GB") {
    return "bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/35";
  }
  if (gpuProduct === "NVIDIA-A100-80GB") {
    if (gpuMode === "mig") {
      return "bg-teal-500/15 text-teal-300 border-teal-500/35";
    }
    return "bg-cyan-500/15 text-cyan-300 border-cyan-500/35";
  }
  if (gpuProduct === "NVIDIA-L40S-48GB") {
    return "bg-sky-500/15 text-sky-300 border-sky-500/35";
  }
  if (gpuProduct === "NVIDIA-L4-24GB") {
    return "bg-indigo-500/15 text-indigo-300 border-indigo-500/35";
  }
  return "bg-slate-700/35 text-slate-300 border-slate-600/40";
}

export function nodeTopologyBadge(node: NodeSnapshot): string {
  if (node.gpuMode === "none" || node.physicalGpuCount === 0) {
    return "CPU Host";
  }
  if (node.gpuMode === "mig") {
    return `MIG ${node.migStrategy !== "none" ? node.migStrategy : "sliced"}`;
  }
  if (node.gpuMode === "time-sliced") {
    const slotsPerGpu =
      node.physicalGpuCount > 0
        ? Math.round(node.gpuLines.length / node.physicalGpuCount)
        : 4;
    return `Shared ×${slotsPerGpu}`;
  }
  if (node.nvlinkDomainSize >= 8 && node.physicalGpuCount >= 8) {
    return "NVSwitch ×8";
  }
  if (node.nvlinkDomainSize === 4 && node.physicalGpuCount === 8) {
    return "Dual NVL ×4";
  }
  if (node.nvlinkDomainSize >= 2) {
    return `NVLink ×${node.nvlinkDomainSize}`;
  }
  return `PCIe ×${node.physicalGpuCount}`;
}

export function formatPct(val: number, decimals = 1): string {
  if (!Number.isFinite(val)) return "0.0%";
  return `${Math.max(0, Math.min(100, val)).toFixed(decimals)}%`;
}

export function formatGiB(mib: number, decimals = 0): string {
  const gib = mib / 1024;
  return `${gib.toFixed(decimals)}G`;
}

export function formatGpuResourceShort(resourceName: string, count: number): string {
  if (!resourceName || resourceName === "none" || count <= 0) {
    return "CPU-only";
  }
  if (resourceName === "nvidia.com/gpu") {
    return `${count}× GPU`;
  }
  if (resourceName === "nvidia.com/gpu.shared") {
    return `${count}× Shared`;
  }
  if (resourceName.startsWith("nvidia.com/mig-")) {
    const profile = resourceName.replace("nvidia.com/mig-", "");
    return `${count}× MIG ${profile}`;
  }
  return `${count}× ${resourceName}`;
}

export function formatWaitDuration(nowMs: number, createdAtMs: number): string {
  if (!createdAtMs || createdAtMs <= 0) return "just now";
  const diffSec = Math.max(1, Math.floor((nowMs - createdAtMs) / 1000));
  if (diffSec < 60) return `${diffSec}s`;
  const mins = Math.floor(diffSec / 60);
  const secs = diffSec % 60;
  if (mins < 60) return `${mins}m ${secs}s`;
  const hrs = Math.floor(mins / 60);
  const remMins = mins % 60;
  return `${hrs}h ${remMins}m`;
}

export interface FailureMeta {
  label: string;
  shortLabel: string;
  badgeClass: string;
  barColor: string;
  hex: string;
}

export const FAILURE_CATEGORY_META: Record<FailureCategory, FailureMeta> = {
  NONE: {
    label: "Healthy / Running",
    shortLabel: "Healthy",
    badgeClass: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
    barColor: "bg-emerald-500",
    hex: "#10b981",
  },
  FRAGMENTED_GPU: {
    label: "GPU Fragmentation",
    shortLabel: "Fragmented GPU",
    badgeClass: "bg-amber-500/15 text-amber-300 border-amber-500/35",
    barColor: "bg-amber-400",
    hex: "#fbbf24",
  },
  NVLINK_DOMAIN_SPLIT: {
    label: "NVLink Domain Split",
    shortLabel: "NVLink Split",
    badgeClass: "bg-violet-500/15 text-violet-300 border-violet-500/35",
    barColor: "bg-violet-400",
    hex: "#a78bfa",
  },
  STRANDED_BY_CPU: {
    label: "Stranded by Host CPU",
    shortLabel: "CPU Stranded",
    badgeClass: "bg-rose-500/15 text-rose-300 border-rose-500/35",
    barColor: "bg-rose-500",
    hex: "#f43f5e",
  },
  STRANDED_BY_RAM: {
    label: "Stranded by Host RAM",
    shortLabel: "RAM Stranded",
    badgeClass: "bg-pink-500/15 text-pink-300 border-pink-500/35",
    barColor: "bg-pink-500",
    hex: "#ec4899",
  },
  MIG_PROFILE_MISMATCH: {
    label: "MIG Profile Mismatch",
    shortLabel: "MIG Mismatch",
    badgeClass: "bg-orange-500/15 text-orange-300 border-orange-500/35",
    barColor: "bg-orange-400",
    hex: "#fb923c",
  },
  TOPOLOGY_RACK_MISMATCH: {
    label: "Rack / Spine Affinity",
    shortLabel: "Rack/Spine Affinity",
    badgeClass: "bg-yellow-500/15 text-yellow-200 border-yellow-500/35",
    barColor: "bg-yellow-400",
    hex: "#facc15",
  },
  UNTOLERATED_TAINT: {
    label: "Untolerated Node Taint",
    shortLabel: "Untolerated Taint",
    badgeClass: "bg-teal-500/15 text-teal-200 border-teal-500/35",
    barColor: "bg-teal-400",
    hex: "#2dd4bf",
  },
  INSUFFICIENT_TOTAL_GPU: {
    label: "Insufficient Cluster GPU",
    shortLabel: "Capacity Exhausted",
    badgeClass: "bg-red-500/15 text-red-300 border-red-500/35",
    barColor: "bg-red-500",
    hex: "#ef4444",
  },
  GANG_QUORUM_WAIT: {
    label: "Gang Quorum Gate",
    shortLabel: "Gang Quorum",
    badgeClass: "bg-cyan-500/15 text-cyan-300 border-cyan-500/35",
    barColor: "bg-cyan-400",
    hex: "#22d3ee",
  },
  SCHEDULER_QUEUE: {
    label: "Scheduler Queue",
    shortLabel: "Queueing",
    badgeClass: "bg-sky-500/15 text-sky-300 border-sky-500/35",
    barColor: "bg-sky-400",
    hex: "#38bdf8",
  },
  QUOTA_QUEUED: {
    label: "Kueue Quota / TAS Queue",
    shortLabel: "Quota Queued",
    badgeClass: "bg-indigo-500/15 text-indigo-300 border-indigo-500/35",
    barColor: "bg-indigo-400",
    hex: "#818cf8",
  },
  PREEMPTED: {
    label: "Preempted / Evicted",
    shortLabel: "Preempted",
    badgeClass: "bg-fuchsia-500/15 text-fuchsia-300 border-fuchsia-500/35",
    barColor: "bg-fuchsia-400",
    hex: "#e879f9",
  },
};

export const STRATEGY_META: Record<
  SchedulingStrategyId,
  { label: string; shortLabel: string; badgeClass: string }
> = {
  kueue: {
    label: "Kueue (v0.18 + TAS)",
    shortLabel: "Kueue + TAS",
    badgeClass: "bg-indigo-500/15 text-indigo-200 border-indigo-400/40",
  },
  "k8s-native": {
    label: "K8s Native Gang (v1.36)",
    shortLabel: "K8s Native Gang",
    badgeClass: "bg-cyan-500/15 text-cyan-200 border-cyan-400/40",
  },
  raw: {
    label: "Raw Scheduler (No Gang)",
    shortLabel: "Raw Scheduler",
    badgeClass: "bg-amber-500/15 text-amber-200 border-amber-400/40",
  },
};

export const SCORING_META: Record<
  ScoringProfileId,
  { label: string; badgeClass: string }
> = {
  spread: {
    label: "Spread",
    badgeClass: "bg-slate-800 text-slate-200 border-slate-700",
  },
  binpack: {
    label: "Bin-Pack",
    badgeClass: "bg-emerald-500/15 text-emerald-200 border-emerald-500/35",
  },
};

export function controllerBadgeLabel(kind: ControllerKind): string | null {
  switch (kind) {
    case "Job":
      return "Job";
    case "JobSet":
      return "JobSet";
    case "Deployment":
      return "Deploy";
    default:
      return null;
  }
}

export function isPartialDeadlock(w: WorkloadItem): boolean {
  return (
    w.admissionStatus === "PartialAllocation" ||
    (w.isGang && w.runningPods > 0 && w.unschedulablePods > 0)
  );
}

export interface FitCodeMeta {
  label: string;
  hex: string;
  badgeClass: string;
  isNearMiss: boolean;
}

export const NODE_FIT_META: Record<NodeFitCode, FitCodeMeta> = {
  FIT: {
    label: "Eligible Fit",
    hex: "#10b981",
    badgeClass: "bg-emerald-500/20 text-emerald-300 border-emerald-400/40",
    isNearMiss: false,
  },
  INSUFFICIENT_FREE_GPU: {
    label: "Fragmented / Low Free GPU",
    hex: "#f59e0b",
    badgeClass: "bg-amber-500/20 text-amber-300 border-amber-400/40",
    isNearMiss: true,
  },
  NVLINK_DOMAIN_SPLIT: {
    label: "NVLink Island Split",
    hex: "#a855f7",
    badgeClass: "bg-violet-500/20 text-violet-300 border-violet-400/40",
    isNearMiss: true,
  },
  STRANDED_BY_CPU: {
    label: "Stranded by Host CPU",
    hex: "#f43f5e",
    badgeClass: "bg-rose-500/20 text-rose-300 border-rose-400/40",
    isNearMiss: true,
  },
  STRANDED_BY_RAM: {
    label: "Stranded by Host RAM",
    hex: "#ec4899",
    badgeClass: "bg-pink-500/20 text-pink-300 border-pink-400/40",
    isNearMiss: true,
  },
  MIG_MODE_MISMATCH: {
    label: "MIG Slice Mismatch",
    hex: "#fb923c",
    badgeClass: "bg-orange-500/20 text-orange-300 border-orange-400/40",
    isNearMiss: true,
  },
  TOPOLOGY_MISMATCH: {
    label: "Spine / Rack Mismatch",
    hex: "#eab308",
    badgeClass: "bg-yellow-500/20 text-yellow-200 border-yellow-400/40",
    isNearMiss: true,
  },
  UNTOLERATED_TAINT: {
    label: "Untolerated Taint",
    hex: "#2dd4bf",
    badgeClass: "bg-teal-500/20 text-teal-200 border-teal-400/40",
    isNearMiss: true,
  },
  WRONG_GPU_SKU: {
    label: "Wrong GPU SKU",
    hex: "#334155",
    badgeClass: "bg-slate-800/80 text-slate-400 border-slate-700",
    isNearMiss: false,
  },
  CPU_ONLY_NODE: {
    label: "CPU-Only Node",
    hex: "#1e293b",
    badgeClass: "bg-slate-900/80 text-slate-500 border-slate-800",
    isNearMiss: false,
  },
};
