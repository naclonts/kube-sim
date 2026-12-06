import {
  AlertTriangle,
  Box,
  Cpu,
  Crosshair,
  DollarSign,
  FileCode2,
  HardDrive,
  Network,
  Server,
  Trash2,
  X,
} from "lucide-react";
import { useState } from "react";
import { clusterStore, useClusterStore } from "../store/clusterStore";
import {
  formatGiB,
  formatPct,
  NODE_FIT_META,
  nodeTopologyBadge,
  shortSkuLabel,
  skuBadgeClasses,
} from "../utils/format";

export function NodeInspectorDrawer() {
  const inspectedNodeName = useClusterStore((s) => s.inspectedNodeName);
  // Subscribe to tickVersion for live 1Hz telemetry inside open inspector
  useClusterStore((s) => s.tickVersion);
  const diagnosisByNode = useClusterStore((s) => s.diagnosisByNode);
  const selectedWorkloadId = useClusterStore((s) => s.selectedWorkloadId);
  const workloads = useClusterStore((s) => s.workloads);
  const connectionState = useClusterStore((s) => s.connectionState);
  const scenarioBusy = useClusterStore((s) => s.scenarioBusy);
  const seedingInProgress = useClusterStore((s) => s.seedingInProgress);
  const [removeError, setRemoveError] = useState<{ nodeName: string; message: string } | null>(null);

  const node = clusterStore.getNodeByName(inspectedNodeName);
  if (!node) return null;

  const xrayEval = diagnosisByNode.get(node.name);
  const cpuAllocPct =
    node.cpuCapacityCores > 0
      ? (node.cpuAllocatedCores / node.cpuCapacityCores) * 100
      : 0;
  const ramAllocPct =
    node.ramCapacityMiB > 0
      ? (node.ramAllocatedMiB / node.ramCapacityMiB) * 100
      : 0;

  // Aggregate unique pods/workloads bound to GPU lines on this node
  const podPlacements = new Map<
    string,
    {
      podName: string;
      workloadId: string | null;
      workloadType: string | null;
      utilProfile: string | null;
      slots: string[];
      avgCompute: number;
      avgVram: number;
    }
  >();

  for (let i = 0; i < node.gpuLines.length; i++) {
    const gl = node.gpuLines[i];
    if (!gl.allocated) continue;
    const key = gl.podName ?? gl.workloadId ?? gl.lineId;
    let entry = podPlacements.get(key);
    if (!entry) {
      entry = {
        podName: gl.podName ?? "bound-pod",
        workloadId: gl.workloadId,
        workloadType: gl.workloadType,
        utilProfile: gl.utilProfile,
        slots: [],
        avgCompute: 0,
        avgVram: 0,
      };
      podPlacements.set(key, entry);
    }
    entry.slots.push(`${gl.lineId} (${gl.profile})`);
    entry.avgCompute += gl.computeUtilPct;
    entry.avgVram += gl.vramUtilPct;
  }

  const placementsList = Array.from(podPlacements.values()).map((p) => ({
    ...p,
    avgCompute: p.slots.length > 0 ? p.avgCompute / p.slots.length : 0,
    avgVram: p.slots.length > 0 ? p.avgVram / p.slots.length : 0,
  }));

  // All pods on this node (GPU and CPU-only): workloads carry nodeName per pod,
  // gpuLines add the slot/util detail for GPU pods.
  const slotsByPod = new Map(placementsList.map((p) => [p.podName, p]));
  const nodePods: Array<{
    name: string;
    workloadId: string | null;
    workloadType: string | null;
    utilProfile: string | null;
    slotCount: number;
  }> = [];
  const seenPods = new Set<string>();
  for (const wl of workloads) {
    for (const p of wl.pods) {
      if (p.nodeName !== node.name) continue;
      seenPods.add(p.name);
      nodePods.push({
        name: p.name,
        workloadId: wl.workloadId,
        workloadType: wl.workloadType,
        utilProfile: wl.utilProfile,
        slotCount: slotsByPod.get(p.name)?.slots.length ?? 0,
      });
    }
  }
  // Slot-bound pods not (yet) reflected in workloads.
  for (const p of placementsList) {
    if (seenPods.has(p.podName)) continue;
    nodePods.push({
      name: p.podName,
      workloadId: p.workloadId,
      workloadType: p.workloadType,
      utilProfile: p.utilProfile,
      slotCount: p.slots.length,
    });
  }
  nodePods.sort((a, b) => a.name.localeCompare(b.name));

  const effectiveGpuCount =
    (node.totalGpuEquivalents * Math.max(0, node.avgGpuComputeUtilPct)) / 100;
  const effectiveHourlyPerActiveGpu =
    effectiveGpuCount >= 0.1 ? node.hourlyCostUsd / effectiveGpuCount : null;

  return (
    <div
      role="dialog"
      aria-label={`Node Inspector: ${node.name}`}
      className="fixed inset-y-0 right-0 z-40 w-full max-w-md border-l border-slate-700/90 bg-panel-900/98 shadow-2xl backdrop-blur-md flex flex-col"
    >
      {/* Header */}
      <div className="flex items-start justify-between gap-2 border-b border-slate-800 px-4 py-3 bg-panel-950">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <Server className="h-4 w-4 shrink-0 text-cyan-400" />
            <h2 className="break-all font-mono text-sm font-bold text-slate-100">
              {node.name}
            </h2>
            <span
              className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold ${skuBadgeClasses(
                node.gpuProduct,
                node.gpuMode
              )}`}
            >
              {shortSkuLabel(node.gpuProduct)}
            </span>
          </div>
          <div className="mt-1 flex flex-wrap items-center gap-1.5 font-mono text-[11px] text-slate-400">
            <span>{node.spine}</span>
            <span>/</span>
            <button
              type="button"
              onClick={() => clusterStore.focusSpineOrRack(node.spine, node.rack)}
              className="text-cyan-300 hover:underline"
              title="Filter Node Grid to this rack"
            >
              {node.rack}
            </button>
            <span>·</span>
            <span>{node.networkTier}</span>
            <span>·</span>
            <span>{nodeTopologyBadge(node)}</span>
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          <button
            type="button"
            onClick={() => clusterStore.openYaml({ kind: "node", name: node.name })}
            aria-label="View Node YAML"
            className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/10 px-2 py-1 font-mono text-[10px] text-amber-200 hover:bg-amber-500/20 transition"
          >
            <FileCode2 className="h-3 w-3" /> {"{ }"} YAML
          </button>
          <button
            type="button"
            onClick={() => clusterStore.inspectNode(null)}
            aria-label="Close Node Inspector"
            className="rounded-md border border-slate-800 bg-slate-900 p-1 text-slate-400 hover:text-white hover:bg-slate-800 transition"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      {/* Body */}
      <div className="flex-1 overflow-y-auto p-4 space-y-4">
        {/* X-Ray Status if active */}
        {xrayEval && (
          <div
            className={`rounded-lg border p-3 font-mono text-xs ${
              NODE_FIT_META[xrayEval.code]?.badgeClass ??
              "border-slate-700 bg-slate-800"
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 font-bold">
              <span className="inline-flex items-center gap-1.5">
                <Crosshair className="h-3.5 w-3.5 shrink-0" />
                X-Ray: {NODE_FIT_META[xrayEval.code]?.label ?? xrayEval.code}
              </span>
              <span className="shrink-0">{xrayEval.fit ? "FITS WORKLOAD" : "REJECTED"}</span>
            </div>
            <p className="mt-1 text-[11px] opacity-95">{xrayEval.detail}</p>
            {selectedWorkloadId && (
              <p className="mt-1 break-all text-[11px] opacity-80">Workload {selectedWorkloadId}</p>
            )}
          </div>
        )}

        {/* Stranding / Fragmentation Alerts */}
        {(node.isStrandedByCpuOrRam || node.isFragmented || node.isIdleHoarded) && (
          <div className="space-y-1.5">
            {node.isStrandedByCpuOrRam && (
              <div className="rounded-md border border-rose-500/45 bg-rose-500/10 px-3 py-2 text-xs font-mono text-rose-200 flex items-start gap-2">
                <AlertTriangle className="h-4 w-4 text-rose-400 shrink-0 mt-0.5" />
                <div>
                  <div className="font-semibold">Host CPU/RAM Stranding GPUs</div>
                  <div className="text-[11px] text-rose-300/90">
                    {node.freeGpuEquivalents} free GPU-equivalents blocked because
                    only {node.cpuCapacityCores - node.cpuAllocatedCores}c free vCPU
                    and{" "}
                    {formatGiB(node.ramCapacityMiB - node.ramAllocatedMiB)} free RAM
                    remain.
                  </div>
                </div>
              </div>
            )}
            {node.isFragmented && (
              <div className="rounded-md border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs font-mono text-amber-200">
                <span className="font-semibold">Fragmented Free Capacity:</span>{" "}
                {node.freeWholeGpus}/{node.physicalGpuCount} free whole GPUs — cannot
                fit full-node 8-GPU pods.
              </div>
            )}
          </div>
        )}

        {/* Hardware & Cost Summary Cards */}
        <div className="grid grid-cols-2 gap-2.5 font-mono text-xs">
          <div className="rounded-lg border border-slate-800 bg-panel-950 p-2.5">
            <div className="text-[10px] uppercase text-slate-500 flex items-center gap-1">
              <Network className="h-3 w-3 text-cyan-400" />
              GPU Summary
            </div>
            <div className="mt-1 text-sm font-bold text-slate-100">
              {node.allocatedGpuEquivalents} / {node.totalGpuEquivalents} GPUs
            </div>
            <div className="mt-0.5 text-[11px] text-emerald-300">
              Compute {formatPct(node.avgGpuComputeUtilPct)} · VRAM{" "}
              {formatPct(node.avgGpuVramUtilPct)}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-panel-950 p-2.5">
            <div className="text-[10px] uppercase text-slate-500 flex items-center gap-1">
              <DollarSign className="h-3 w-3 text-emerald-400" />
              Node Economics
            </div>
            <div className="mt-1 text-sm font-bold text-slate-100">
              ${node.hourlyCostUsd.toFixed(2)}/hr
            </div>
            <div className="mt-0.5 text-[11px] text-slate-400">
              {effectiveHourlyPerActiveGpu
                ? `Eff: $${effectiveHourlyPerActiveGpu.toFixed(2)}/util-GPU-hr`
                : node.totalGpuEquivalents > 0
                  ? "Idle / Unutilized GPUs"
                  : "CPU Worker Pool"}
            </div>
          </div>
        </div>

        {/* Host CPU & Memory Detail */}
        <div className="rounded-lg border border-slate-800 bg-panel-950 p-3 space-y-2.5 font-mono text-xs">
          <div className="text-[10px] uppercase tracking-wider text-slate-400 font-semibold">
            Host Compute &amp; Memory Lines
          </div>

          <div>
            <div className="flex justify-between text-[11px]">
              <span className="inline-flex items-center gap-1 text-slate-200">
                <Cpu className="h-3 w-3 text-sky-400" />
                CPU ({node.cpuAllocatedCores}/{node.cpuCapacityCores} cores)
              </span>
              <span className="text-cyan-300">
                Alloc {formatPct(cpuAllocPct, 0)} · Util {formatPct(node.cpuUtilPct)}
              </span>
            </div>
            <div className="relative mt-1 h-2.5 rounded bg-slate-900 border border-slate-800 overflow-hidden">
              <div
                className="absolute inset-y-0 left-0 bg-sky-500/30 border-r border-sky-400"
                style={{ width: `${Math.min(100, cpuAllocPct)}%` }}
              />
              <div
                className="absolute inset-y-0 left-0 bg-cyan-400"
                style={{ width: `${Math.min(100, node.cpuUtilPct)}%` }}
              />
            </div>
          </div>

          <div>
            <div className="flex justify-between text-[11px]">
              <span className="inline-flex items-center gap-1 text-slate-200">
                <HardDrive className="h-3 w-3 text-indigo-400" />
                RAM ({formatGiB(node.ramAllocatedMiB)}/
                {formatGiB(node.ramCapacityMiB)})
              </span>
              <span className="text-violet-300">
                Alloc {formatPct(ramAllocPct, 0)} · Util {formatPct(node.ramUtilPct)}
              </span>
            </div>
            <div className="relative mt-1 h-2.5 rounded bg-slate-900 border border-slate-800 overflow-hidden">
              <div
                className="absolute inset-y-0 left-0 bg-indigo-500/30 border-r border-indigo-400"
                style={{ width: `${Math.min(100, ramAllocPct)}%` }}
              />
              <div
                className="absolute inset-y-0 left-0 bg-violet-400"
                style={{ width: `${Math.min(100, node.ramUtilPct)}%` }}
              />
            </div>
          </div>
        </div>

        {/* Complete Per-Slot GPU / MIG / Shared Table */}
        {node.gpuLines.length > 0 && (
          <div className="rounded-lg border border-slate-800 bg-panel-950 p-3 space-y-2 font-mono text-xs">
            <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-slate-400 font-semibold">
              <span>
                Per-Slot GPU / {node.gpuMode.toUpperCase()} Partitioning (
                {node.gpuLines.length} lines)
              </span>
              <span>NVLink Domain Size: {node.nvlinkDomainSize}</span>
            </div>

            <div className="space-y-1.5">
              {node.gpuLines.map((gl) => (
                <div
                  key={gl.lineId}
                  className="rounded border border-slate-800/90 bg-panel-900/80 p-2 space-y-1"
                >
                  <div className="flex items-center justify-between text-[11px]">
                    <span className="font-semibold text-slate-200">
                      {gl.lineId}{" "}
                      <span className="text-slate-400 font-normal">
                        ({gl.profile} · NVL{gl.nvlinkDomainId} ·{" "}
                        {Math.round(gl.vramCapacityMiB / 1024)}GiB)
                      </span>
                    </span>
                    <span
                      className={
                        gl.allocated
                          ? gl.computeUtilPct < 15
                            ? "text-rose-300 font-semibold"
                            : "text-emerald-300 font-semibold"
                          : "text-slate-500"
                      }
                    >
                      {gl.allocated
                        ? `${gl.computeUtilPct.toFixed(1)}% compute`
                        : "UNALLOCATED"}
                    </span>
                  </div>

                  {gl.allocated && (
                    <>
                      <div className="h-1.5 w-full rounded bg-slate-950 overflow-hidden">
                        <div
                          className={`h-full ${
                            gl.computeUtilPct < 15
                              ? "bg-rose-500"
                              : "bg-emerald-400"
                          }`}
                          style={{ width: `${Math.min(100, gl.computeUtilPct)}%` }}
                        />
                      </div>
                      <div className="flex items-center justify-between text-[10px] text-slate-400">
                        <span className="truncate">
                          Pod: {gl.podName ?? "bound"} ({gl.utilProfile ?? "active"})
                        </span>
                        <span className="text-violet-300 shrink-0">
                          VRAM {gl.vramUtilPct.toFixed(0)}%
                        </span>
                      </div>
                    </>
                  )}
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Bound Pod / Workload Placements */}
        <div className="rounded-lg border border-slate-800 bg-panel-950 p-3 space-y-2 font-mono text-xs">
          <div className="flex items-center justify-between text-[10px] uppercase tracking-wider text-slate-400 font-semibold">
            <span className="inline-flex items-center gap-1">
              <Box className="h-3 w-3 text-cyan-400" />
              Pods on this Node ({nodePods.length})
            </span>
            <span>Total Host Pods: {node.podCount}</span>
          </div>

          {nodePods.length === 0 ? (
            <div className="text-[11px] text-slate-500 py-1">
              No pods currently placed on this node.
            </div>
          ) : (
            <div className="space-y-1.5">
              {nodePods.map((p) => (
                <div
                  key={p.name}
                  data-testid={`node-pod-${p.name}`}
                  className="rounded border border-slate-800 bg-panel-900 px-2.5 py-2 flex items-center justify-between gap-2"
                >
                  <div className="min-w-0">
                    <div className="font-semibold text-slate-200 truncate text-[11px]">
                      {p.name}
                    </div>
                    <div className="text-[10px] text-slate-400 truncate">
                      {p.workloadType ?? "workload"} · {p.utilProfile ?? "standard"} ·{" "}
                      {p.slotCount > 0 ? `${p.slotCount} GPU slot(s)` : "CPU only"}
                    </div>
                  </div>
                  <div className="flex shrink-0 items-center gap-1">
                    <button
                      type="button"
                      onClick={() => clusterStore.openYaml({ kind: "pod", name: p.name })}
                      className="rounded border border-amber-500/40 bg-amber-500/10 hover:bg-amber-500/20 px-1.5 py-0.5 text-[10px] text-amber-200 transition"
                    >
                      {"{ }"} YAML
                    </button>
                    {p.workloadId && (
                      <>
                        <button
                          type="button"
                          onClick={() => clusterStore.focusWorkload(p.workloadId ?? "")}
                          className="rounded border border-violet-500/40 bg-violet-500/10 hover:bg-violet-500/20 px-1.5 py-0.5 text-[10px] text-violet-200 transition"
                          title="Open this workload in the Workloads view"
                        >
                          View in Workloads
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            clusterStore.updateFilters({ search: p.workloadId ?? "" })
                          }
                          className="rounded border border-cyan-500/35 bg-cyan-500/10 hover:bg-cyan-500/20 px-1.5 py-0.5 text-[10px] text-cyan-200 transition"
                          title="Filter Node Grid to all hosts running this workload"
                        >
                          Filter Peers
                        </button>
                      </>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {node.simulatorManaged !== false && (
        <div className="shrink-0 border-t border-slate-800 bg-panel-950 px-4 py-3">
          <button
            type="button"
            disabled={scenarioBusy || seedingInProgress || (connectionState !== "live" && connectionState !== "offline-preview")}
            onClick={async () => {
              if (node.podCount > 0 && !window.confirm(`Remove ${node.name} and its simulated pods?`)) return;
              setRemoveError(null);
              if (!(await clusterStore.removeNode(node.name))) {
                const message = clusterStore.getState().scenarioError;
                if (message) setRemoveError({ nodeName: node.name, message });
              }
            }}
            className="inline-flex items-center gap-1.5 rounded-md border border-rose-500/40 bg-rose-500/10 px-2.5 py-1 font-mono text-xs text-rose-200 hover:bg-rose-500/20 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
            Remove node
          </button>
          {removeError?.nodeName === node.name && (
            <p role="status" className="mt-2 text-xs text-rose-300">{removeError.message}</p>
          )}
        </div>
      )}
    </div>
  );
}
