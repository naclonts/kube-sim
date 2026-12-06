import { AlertTriangle, Cpu, Crosshair, FileCode2, HardDrive, Layers } from "lucide-react";
import { clusterStore } from "../store/clusterStore";
import type {
  GpuLine,
  NodeFitEvaluation,
  NodeSnapshot,
} from "../types/cluster";
import {
  formatGiB,
  NODE_FIT_META,
  nodeTopologyBadge,
  shortSkuLabel,
  skuBadgeClasses,
} from "../utils/format";

interface NodeCardProps {
  node: NodeSnapshot;
  isInspected: boolean;
  xrayEvaluation?: NodeFitEvaluation;
  onSelect: (nodeName: string) => void;
}

interface LineGroup {
  groupId: string;
  groupLabel: string;
  isNvlinkGroup: boolean;
  lines: GpuLine[];
}

function groupNodeGpuLines(node: NodeSnapshot): LineGroup[] {
  if (node.gpuLines.length === 0) return [];

  // Group whole GPUs by NVLink domain when NVLink islands exist (e.g. NVL0: GPU 0..3, NVL1: GPU 4..7)
  if (node.gpuMode === "whole" && node.nvlinkDomainSize >= 2) {
    const map = new Map<number, GpuLine[]>();
    for (let i = 0; i < node.gpuLines.length; i++) {
      const l = node.gpuLines[i];
      let arr = map.get(l.nvlinkDomainId);
      if (!arr) {
        arr = [];
        map.set(l.nvlinkDomainId, arr);
      }
      arr.push(l);
    }
    return Array.from(map.entries()).map(([domainId, lines]) => ({
      groupId: `nvl-${domainId}`,
      groupLabel: `NVL${domainId}`,
      isNvlinkGroup: true,
      lines,
    }));
  }

  // Group MIG slices or Time-Sliced shared slots by physical GPU index
  if (node.gpuMode === "mig" || node.gpuMode === "time-sliced") {
    const map = new Map<number, GpuLine[]>();
    for (let i = 0; i < node.gpuLines.length; i++) {
      const l = node.gpuLines[i];
      let arr = map.get(l.physicalGpuIndex);
      if (!arr) {
        arr = [];
        map.set(l.physicalGpuIndex, arr);
      }
      arr.push(l);
    }
    return Array.from(map.entries()).map(([gpuIdx, lines]) => ({
      groupId: `phys-${gpuIdx}`,
      groupLabel: `G${gpuIdx}`,
      isNvlinkGroup: false,
      lines,
    }));
  }

  // Single PCIe whole GPUs
  return [
    {
      groupId: "pcie",
      groupLabel: "PCIe",
      isNvlinkGroup: false,
      lines: node.gpuLines,
    },
  ];
}

function formatLineLabel(line: GpuLine, mode: NodeSnapshot["gpuMode"]): string {
  if (mode === "whole") {
    return `GPU ${line.physicalGpuIndex}`;
  }
  if (mode === "mig") {
    return `${line.profile}`;
  }
  if (mode === "time-sliced") {
    const slicePart = line.lineId.split("/")[1] ?? "slot";
    return `${slicePart.replace("slice-", "s")}`;
  }
  return line.lineId;
}

function computeBarClass(computePct: number, utilProfile: string | null): string {
  if (computePct < 15 || utilProfile === "idle-hoarder") {
    return "bg-rose-500";
  }
  if (computePct < 42) {
    return "bg-amber-400";
  }
  if (computePct < 72) {
    return "bg-cyan-400";
  }
  return "bg-emerald-400";
}

export function NodeCard({
  node,
  isInspected,
  xrayEvaluation,
  onSelect,
}: NodeCardProps) {
  const cpuAllocPct =
    node.cpuCapacityCores > 0
      ? Math.min(100, (node.cpuAllocatedCores / node.cpuCapacityCores) * 100)
      : 0;
  const ramAllocPct =
    node.ramCapacityMiB > 0
      ? Math.min(100, (node.ramAllocatedMiB / node.ramCapacityMiB) * 100)
      : 0;

  const freeCpuCores = Math.max(0, node.cpuCapacityCores - node.cpuAllocatedCores);
  const freeRamMiB = Math.max(0, node.ramCapacityMiB - node.ramAllocatedMiB);
  const cpuStrandingThisNode =
    node.freeGpuEquivalents > 0 && freeCpuCores < 4;
  const ramStrandingThisNode =
    node.freeGpuEquivalents > 0 && freeRamMiB < 16 * 1024;

  const groups = groupNodeGpuLines(node);

  // Card border emphasis based on X-Ray or selection or stranding
  let borderClass = "border-slate-800/90 hover:border-slate-700";
  if (isInspected) {
    borderClass = "border-cyan-400 ring-1 ring-cyan-400/50";
  } else if (xrayEvaluation) {
    if (xrayEvaluation.fit) {
      borderClass = "border-emerald-400/80 ring-1 ring-emerald-500/30";
    } else if (NODE_FIT_META[xrayEvaluation.code]?.isNearMiss) {
      borderClass = "border-violet-400/60";
    } else {
      borderClass = "border-slate-800/60 opacity-65";
    }
  } else if (node.isStrandedByCpuOrRam) {
    borderClass = "border-rose-500/45 hover:border-rose-400/70";
  } else if (node.isFragmented) {
    borderClass = "border-amber-500/35 hover:border-amber-400/60";
  }

  const shortSpineRack = `${node.spine.replace("spine-", "s")}·${
    node.rack.split("-").pop() ?? node.rack
  }`;

  return (
    <article
      data-testid={`node-card-${node.name}`}
      onClick={() => onSelect(node.name)}
      className={`group rounded-lg border bg-panel-900/95 p-2.5 shadow-sm transition cursor-pointer flex flex-col justify-between ${borderClass}`}
    >
      {/* 1. Card Header: Node Name, Spine/Rack, SKU Pill, Mode/NVLink Badge, Alert Badges */}
      <div>
        <div className="flex items-start justify-between gap-1.5">
          <div className="min-w-0">
            <div className="flex items-center gap-1.5">
              <span
                className={`h-1.5 w-1.5 rounded-full shrink-0 ${
                  node.ready ? "bg-emerald-400" : "bg-rose-500"
                }`}
              />
              <h3 className="font-mono text-xs font-bold text-slate-100 truncate">
                <button
                  type="button"
                  className="block max-w-full truncate rounded text-left hover:text-cyan-200 focus-visible:ring-1 focus-visible:ring-cyan-400"
                  aria-label={`Inspect node ${node.name}`}
                  onClick={(event) => {
                    event.stopPropagation();
                    onSelect(node.name);
                  }}
                >
                  {node.name}
                </button>
              </h3>
            </div>
            <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[10px] font-mono text-slate-400">
              <span className="rounded bg-slate-950 border border-slate-800 px-1 py-0.2 text-slate-400">
                {shortSpineRack}
              </span>
              <span className="rounded bg-slate-800/80 border border-slate-700/70 px-1.5 py-0.2 text-slate-300">
                {nodeTopologyBadge(node)}
              </span>
              {node.isStrandedByCpuOrRam && (
                <span className="inline-flex items-center gap-0.5 rounded bg-rose-500/20 border border-rose-500/40 px-1 py-0.2 text-[9px] font-semibold text-rose-300">
                  <AlertTriangle className="h-2.5 w-2.5" />
                  STRANDED
                </span>
              )}
              {!node.isStrandedByCpuOrRam && node.isFragmented && (
                <span className="rounded bg-amber-500/15 border border-amber-500/35 px-1 py-0.2 text-[9px] font-semibold text-amber-300">
                  FRAG ({node.freeWholeGpus} free)
                </span>
              )}
              {node.isIdleHoarded && (
                <span className="rounded bg-orange-500/15 border border-orange-500/35 px-1 py-0.2 text-[9px] font-semibold text-orange-300">
                  HOARDED
                </span>
              )}
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-1">
            <button
              type="button"
              aria-label={`View YAML for ${node.name}`}
              title="View Node YAML"
              onClick={(e) => {
                e.stopPropagation();
                clusterStore.openYaml({ kind: "node", name: node.name });
              }}
              className="rounded border border-amber-500/35 bg-amber-500/10 p-0.5 text-amber-200 hover:bg-amber-500/25 transition"
            >
              <FileCode2 className="h-3 w-3" />
            </button>
            <span
              className={`rounded border px-1.5 py-0.5 font-mono text-[10px] font-semibold ${skuBadgeClasses(
                node.gpuProduct,
                node.gpuMode
              )}`}
            >
              {shortSkuLabel(node.gpuProduct)}
            </span>
          </div>
        </div>

        {/* 2. X-Ray Diagnostic Banner (when workload diagnosis is active) */}
        {xrayEvaluation && (
          <div
            className={`mt-2 rounded border px-2 py-1 text-[10px] font-mono ${
              NODE_FIT_META[xrayEvaluation.code]?.badgeClass ??
              "bg-slate-800 text-slate-300 border-slate-700"
            }`}
          >
            <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 font-semibold">
              <span className="inline-flex items-center gap-1">
                <Crosshair className="h-2.5 w-2.5 shrink-0" />
                {NODE_FIT_META[xrayEvaluation.code]?.label ?? xrayEvaluation.code}
              </span>
              <span className="shrink-0">{xrayEvaluation.fit ? "ELIGIBLE" : "REJECTED"}</span>
            </div>
            <div className="mt-0.5 text-[9.5px] opacity-90 leading-tight">
              {xrayEvaluation.detail}
            </div>
          </div>
        )}

        {/* 3. Individual GPU / MIG / Shared Lines (Crisp Horizontal Dual-Indicator Bars) */}
        <div className="mt-2.5 space-y-1.5">
          {groups.length > 0 ? (
            groups.map((grp) => (
              <div
                key={grp.groupId}
                className="flex items-stretch gap-1.5"
              >
                {/* Left NVLink Domain / Physical GPU Bracket */}
                <div
                  className={`w-8 shrink-0 rounded-l border-l-2 pl-1 flex flex-col justify-center font-mono text-[9px] select-none ${
                    grp.isNvlinkGroup
                      ? "border-cyan-500/60 bg-cyan-950/20 text-cyan-300/90"
                      : "border-slate-700 bg-slate-950/40 text-slate-400"
                  }`}
                  title={
                    grp.isNvlinkGroup
                      ? `NVLink Island ${grp.groupLabel} (${grp.lines.length} GPUs)`
                      : `Physical GPU ${grp.groupLabel} (${grp.lines.length} slices)`
                  }
                >
                  <span className="font-semibold leading-none">{grp.groupLabel}</span>
                </div>

                {/* Individual GpuLine Horizontal Rows */}
                <div className="flex-1 min-w-0 space-y-1">
                  {grp.lines.map((line) => {
                    const label = formatLineLabel(line, node.gpuMode);
                    const vramGiB = Math.round(line.vramCapacityMiB / 1024);

                    if (!line.allocated) {
                      // Unallocated / Free GPU or MIG line
                      const freeHighlight = node.isStrandedByCpuOrRam
                        ? "border-rose-500/45 bg-rose-950/20 text-rose-300/90"
                        : node.isFragmented
                          ? "border-amber-500/40 bg-amber-950/15 text-amber-300/90"
                          : "border-slate-800 bg-panel-950/70 text-slate-500";

                      return (
                        <div
                          key={line.lineId}
                          title={`${line.lineId} (${line.profile}, ${vramGiB}GiB VRAM) — FREE${
                            node.isStrandedByCpuOrRam
                              ? " [STRANDED BY HOST CPU/RAM]"
                              : ""
                          }`}
                          className="flex items-center gap-1.5 h-4 font-mono text-[10px]"
                        >
                          <span className="w-14 shrink-0 truncate text-slate-400">
                            {label}
                          </span>
                          <div
                            className={`relative flex-1 h-3.5 rounded-xs border border-dashed px-1.5 flex items-center justify-between ${freeHighlight}`}
                          >
                            <span className="text-[8.5px] uppercase tracking-wider">
                              {node.isStrandedByCpuOrRam
                                ? `STRANDED · ${vramGiB}G`
                                : `FREE · ${vramGiB}G`}
                            </span>
                            <span className="text-[8.5px] opacity-75">0%</span>
                          </div>
                        </div>
                      );
                    }

                    // Allocated GPU / MIG / Shared line:
                    // Outer solid frame = 100% Allocated slot; Inner vibrant bar = Actual Compute %; Bottom micro-bar = VRAM %
                    const compPct = Math.max(0, Math.min(100, line.computeUtilPct));
                    const vramPct = Math.max(0, Math.min(100, line.vramUtilPct));
                    const isHoarder =
                      compPct < 15 || line.utilProfile === "idle-hoarder";

                    return (
                      <div
                        key={line.lineId}
                        title={`${line.lineId} (${line.profile}) · Workload: ${
                          line.workloadId ?? "bound"
                        } (${line.podName ?? ""}) · Profile: ${
                          line.utilProfile ?? "active"
                        } · Compute: ${compPct.toFixed(1)}% · VRAM: ${vramPct.toFixed(
                          1
                        )}% (${vramGiB}GiB)`}
                        className="flex items-center gap-1.5 h-4 font-mono text-[10px]"
                      >
                        <span className="w-14 shrink-0 truncate text-slate-300">
                          {label}
                        </span>

                        {/* Dual-layer Allocated Track + Actual Compute Fill + VRAM Sub-Line */}
                        <div
                          className={`relative flex-1 h-3.5 rounded-xs border overflow-hidden ${
                            isHoarder
                              ? "border-rose-500/45 bg-rose-950/30"
                              : "border-sky-500/35 bg-sky-950/25"
                          }`}
                        >
                          {/* Inner Actual Compute % Bar */}
                          <div
                            className={`absolute top-0 left-0 bottom-[2px] transition-all duration-300 ${computeBarClass(
                              compPct,
                              line.utilProfile
                            )}`}
                            style={{ width: `${compPct}%`, opacity: 0.85 }}
                          />

                          {/* Bottom 2px VRAM Utilization Line */}
                          <div
                            className="absolute bottom-0 left-0 h-[2px] bg-violet-400/90 transition-all duration-300"
                            style={{ width: `${vramPct}%` }}
                          />

                          {/* Crisp Inline Overlay Label: Bound Workload + Compute % */}
                          <div className="relative z-10 h-full px-1.5 flex items-center justify-between text-[9px] leading-none">
                            <span className="truncate max-w-[115px] text-slate-100 drop-shadow-[0_1px_1px_rgba(0,0,0,0.9)]">
                              {line.workloadId ?? line.podName ?? "allocated"}
                            </span>
                            <span
                              className={`shrink-0 font-bold tabular-nums drop-shadow-[0_1px_1px_rgba(0,0,0,0.95)] ${
                                isHoarder ? "text-rose-200" : "text-white"
                              }`}
                            >
                              {Math.round(compPct)}%
                            </span>
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            ))
          ) : (
            <div className="rounded border border-slate-800/80 bg-panel-950/60 px-2 py-1.5 flex items-center justify-between font-mono text-[10px] text-slate-400">
              <span className="inline-flex items-center gap-1">
                <Layers className="h-3 w-3 text-slate-500" />
                CPU-Standard Worker Pool
              </span>
              <span>{node.podCount} pods</span>
            </div>
          )}
        </div>
      </div>

      {/* 4. Host CPU & Host RAM Lines (Allocated vs Actual Utilization + Stranding Highlight) */}
      <div className="mt-2.5 pt-2 border-t border-slate-800/80 space-y-1.5">
        {/* Host CPU Line */}
        <div
          className="flex items-center gap-1.5 font-mono text-[10px]"
          title={`Host CPU: ${node.cpuAllocatedCores}/${node.cpuCapacityCores} cores allocated (${cpuAllocPct.toFixed(
            0
          )}%), ${node.cpuUtilPct.toFixed(1)}% actual utilization (${freeCpuCores}c free)`}
        >
          <span
            className={`w-10 shrink-0 inline-flex items-center gap-0.5 font-semibold ${
              cpuStrandingThisNode ? "text-rose-300" : "text-slate-300"
            }`}
          >
            <Cpu className="h-2.5 w-2.5 text-sky-400 shrink-0" />
            CPU
          </span>

          <div
            className={`relative flex-1 h-3.5 rounded-xs border overflow-hidden ${
              cpuStrandingThisNode
                ? "border-rose-500/60 bg-rose-950/35"
                : "border-slate-800 bg-panel-950"
            }`}
          >
            {/* Outer Allocated CPU Frame */}
            <div
              className={`absolute inset-y-0 left-0 border-r ${
                cpuStrandingThisNode
                  ? "bg-rose-500/25 border-rose-400"
                  : "bg-sky-500/25 border-sky-400/80"
              }`}
              style={{ width: `${cpuAllocPct}%` }}
            />
            {/* Inner Actual CPU Utilization Fill */}
            <div
              className={`absolute inset-y-0 left-0 transition-all duration-300 ${
                cpuStrandingThisNode ? "bg-rose-500/85" : "bg-cyan-400/80"
              }`}
              style={{ width: `${Math.min(100, Math.max(0, node.cpuUtilPct))}%` }}
            />
            <div className="relative z-10 h-full px-1.5 flex items-center justify-between text-[9px] tabular-nums text-slate-100 drop-shadow-[0_1px_1px_rgba(0,0,0,0.9)]">
              <span>
                {node.cpuAllocatedCores}/{node.cpuCapacityCores}c alloc
              </span>
              <span className="font-semibold">
                {Math.round(node.cpuUtilPct)}% util
              </span>
            </div>
          </div>
        </div>

        {/* Host RAM Line */}
        <div
          className="flex items-center gap-1.5 font-mono text-[10px]"
          title={`Host RAM: ${formatGiB(node.ramAllocatedMiB)}/${formatGiB(
            node.ramCapacityMiB
          )} allocated (${ramAllocPct.toFixed(0)}%), ${node.ramUtilPct.toFixed(
            1
          )}% actual utilization (${formatGiB(freeRamMiB)} free)`}
        >
          <span
            className={`w-10 shrink-0 inline-flex items-center gap-0.5 font-semibold ${
              ramStrandingThisNode ? "text-rose-300" : "text-slate-300"
            }`}
          >
            <HardDrive className="h-2.5 w-2.5 text-indigo-400 shrink-0" />
            RAM
          </span>

          <div
            className={`relative flex-1 h-3.5 rounded-xs border overflow-hidden ${
              ramStrandingThisNode
                ? "border-rose-500/60 bg-rose-950/35"
                : "border-slate-800 bg-panel-950"
            }`}
          >
            {/* Outer Allocated RAM Frame */}
            <div
              className={`absolute inset-y-0 left-0 border-r ${
                ramStrandingThisNode
                  ? "bg-rose-500/25 border-rose-400"
                  : "bg-indigo-500/25 border-indigo-400/80"
              }`}
              style={{ width: `${ramAllocPct}%` }}
            />
            {/* Inner Actual RAM Utilization Fill */}
            <div
              className={`absolute inset-y-0 left-0 transition-all duration-300 ${
                ramStrandingThisNode ? "bg-rose-500/85" : "bg-violet-400/80"
              }`}
              style={{ width: `${Math.min(100, Math.max(0, node.ramUtilPct))}%` }}
            />
            <div className="relative z-10 h-full px-1.5 flex items-center justify-between text-[9px] tabular-nums text-slate-100 drop-shadow-[0_1px_1px_rgba(0,0,0,0.9)]">
              <span>
                {formatGiB(node.ramAllocatedMiB)}/{formatGiB(node.ramCapacityMiB)}{" "}
                alloc
              </span>
              <span className="font-semibold">
                {Math.round(node.ramUtilPct)}% util
              </span>
            </div>
          </div>
        </div>
      </div>
    </article>
  );
}
