import type { ClusterSnapshot, GpuLine, NodeSnapshot, WorkloadItem, WorkloadPodSummary } from "../types/cluster";
import { FAILURE_CATEGORY_META } from "./format";

type StrategyFields = Pick<WorkloadItem, "controllerKind" | "schedulerStrategy" | "queueName" | "admissionStatus">;
type SavedWorkload = Omit<WorkloadItem, keyof StrategyFields> & Partial<StrategyFields>;

type OfflineScenario = Pick<ClusterSnapshot, "activePreset" | "nodes"> &
  Partial<Pick<ClusterSnapshot, "activeStrategy" | "scoringProfile">> & {
  version: 1;
  mode: "offline";
  workloads: SavedWorkload[];
};

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

type FieldType = "string" | "number" | "boolean" | "nullableString";

function hasFields(record: Record<string, unknown>, type: FieldType, names: readonly string[]): boolean {
  return names.every((name) => {
    const value = record[name];
    if (type === "nullableString") return value === null || typeof value === "string";
    if (type === "number") return typeof value === "number" && Number.isFinite(value);
    return typeof value === type;
  });
}

function isGpuLine(value: unknown): value is GpuLine {
  return isRecord(value) &&
    hasFields(value, "string", ["lineId", "profile"]) &&
    hasFields(value, "nullableString", ["podName", "workloadId", "workloadType", "utilProfile"]) &&
    hasFields(value, "boolean", ["allocated"]) &&
    hasFields(value, "number", [
      "physicalGpuIndex", "nvlinkDomainId", "gpuEquivalent", "vramCapacityMiB",
      "computeUtilPct", "vramAllocatedMiB", "vramUtilPct",
    ]);
}

function isNode(value: unknown): value is NodeSnapshot {
  return isRecord(value) &&
    hasFields(value, "string", [
      "name", "spine", "rack", "zone", "nodePool", "networkTier", "gpuProduct", "migStrategy",
    ]) &&
    (value.gpuMode === "whole" || value.gpuMode === "mig" ||
      value.gpuMode === "time-sliced" || value.gpuMode === "none") &&
    hasFields(value, "boolean", ["ready", "isFragmented", "isStrandedByCpuOrRam", "isIdleHoarded"]) &&
    hasFields(value, "number", [
      "physicalGpuCount", "nvlinkDomainSize", "hourlyCostUsd",
      "cpuCapacityCores", "cpuAllocatedCores", "cpuUtilPct",
      "ramCapacityMiB", "ramAllocatedMiB", "ramUtilPct",
      "totalGpuEquivalents", "allocatedGpuEquivalents", "freeGpuEquivalents", "freeWholeGpus",
      "avgGpuComputeUtilPct", "avgGpuVramUtilPct", "podCount",
    ]) &&
    Array.isArray(value.gpuLines) && value.gpuLines.every(isGpuLine);
}

function isWorkloadPhase(phase: unknown): boolean {
  return phase === "Running" || phase === "Pending" || phase === "Unschedulable";
}

function isPod(value: unknown): value is WorkloadPodSummary {
  return isRecord(value) && typeof value.name === "string" && isWorkloadPhase(value.phase) &&
    hasFields(value, "nullableString", ["nodeName", "schedulerMessage"]);
}

function isStrategy(value: unknown): boolean {
  return value === "kueue" || value === "k8s-native" || value === "raw";
}

function isWorkload(value: unknown): value is SavedWorkload {
  return isRecord(value) && isWorkloadPhase(value.phase) &&
    hasFields(value, "string", [
      "workloadId", "workloadType", "priorityClass", "utilProfile", "gpuResourceName",
    ]) &&
    typeof value.failureCategory === "string" && Object.hasOwn(FAILURE_CATEGORY_META, value.failureCategory) &&
    hasFields(value, "nullableString", [
      "schedulerMessage", "gangId", "targetGpuSku", "requiredSpine",
    ]) &&
    (value.controllerKind === undefined || value.controllerKind === "Pod" ||
      value.controllerKind === "Job" || value.controllerKind === "JobSet" || value.controllerKind === "Deployment") &&
    (value.schedulerStrategy === undefined || isStrategy(value.schedulerStrategy)) &&
    (value.queueName === undefined || hasFields(value, "nullableString", ["queueName"])) &&
    (value.admissionStatus === undefined || hasFields(value, "nullableString", ["admissionStatus"])) &&
    hasFields(value, "boolean", ["isGang", "nvlinkContiguous", "requiredRackTopology"]) &&
    hasFields(value, "number", [
      "totalPods", "runningPods", "pendingPods", "unschedulablePods", "perPodGpuRequest",
      "perPodCpuCores", "perPodRamMiB", "createdAtEpochMs",
    ]) &&
    Array.isArray(value.pods) && value.pods.every(isPod);
}

export function isOfflineScenario(value: object): value is OfflineScenario {
  return isRecord(value) && value.version === 1 && value.mode === "offline" &&
    hasFields(value, "nullableString", ["activePreset"]) &&
    (value.activeStrategy === undefined || isStrategy(value.activeStrategy)) &&
    (value.scoringProfile === undefined || value.scoringProfile === "spread" || value.scoringProfile === "binpack") &&
    Array.isArray(value.nodes) && value.nodes.every(isNode) &&
    new Set(value.nodes.map((node) => node.name)).size === value.nodes.length &&
    Array.isArray(value.workloads) && value.workloads.every(isWorkload);
}

export function readScenarioFile(contents: string, mode: "live" | "offline"): Record<string, unknown> {
  let data: unknown;
  try {
    data = JSON.parse(contents);
  } catch {
    throw new Error("Choose a valid scenario JSON file.");
  }
  if (!isRecord(data) || data.version !== 1 || (data.mode !== "live" && data.mode !== "offline")) {
    throw new Error("This file is not a supported kube-sim scenario.");
  }
  if (data.mode !== mode) {
    const requiredMode = data.mode === "offline" ? "Offline Preview" : "the live backend";
    throw new Error(`Open this scenario in ${requiredMode}.`);
  }
  return data;
}

export function downloadScenario(scenario: unknown): void {
  const blob = new Blob([JSON.stringify(scenario)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = "kube-sim-scenario.json";
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(URL.revokeObjectURL.bind(URL, url), 1000);
}
