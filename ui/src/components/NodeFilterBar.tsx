import { Filter, RotateCcw, Search, X } from "lucide-react";
import { clusterStore, useClusterStore } from "../store/clusterStore";
import type { GpuMode, NodeQuickFilter, NodeSortBy } from "../types/cluster";
import { NODE_FIT_META, shortSkuLabel } from "../utils/format";

interface NodeFilterBarProps {
  totalNodes: number;
  filteredCount: number;
  counts: {
    fragmented: number;
    stranded: number;
    idleHoarded: number;
    freeGpu: number;
  };
}

export function NodeFilterBar({
  totalNodes,
  filteredCount,
  counts,
}: NodeFilterBarProps) {
  const filters = useClusterStore((s) => s.filters);
  const skuBreakdown = useClusterStore((s) => s.metrics.skuBreakdown);
  const selectedWorkloadId = useClusterStore((s) => s.selectedWorkloadId);
  const nodes = useClusterStore((s) => s.nodes);

  // Unique spines for quick dropdown
  const spines = Array.from(new Set(nodes.map((n) => n.spine))).sort();

  const hasActiveFilter =
    filters.search !== "" ||
    filters.quickFilter !== "all" ||
    filters.sku !== "all" ||
    filters.mode !== "all" ||
    filters.spine !== null ||
    filters.rack !== null ||
    filters.xrayCode !== null;

  const quickButtons: {
    id: NodeQuickFilter;
    label: string;
    count?: number;
    accent?: string;
  }[] = [
    { id: "all", label: "All", count: totalNodes },
    {
      id: "fragmented",
      label: "Fragmented",
      count: counts.fragmented,
      accent: "text-amber-300",
    },
    {
      id: "stranded",
      label: "CPU/RAM Stranded",
      count: counts.stranded,
      accent: "text-rose-300",
    },
    {
      id: "idle-hoarded",
      label: "Idle Hoarders",
      count: counts.idleHoarded,
      accent: "text-orange-300",
    },
    {
      id: "free-gpu",
      label: "Has Free GPUs",
      count: counts.freeGpu,
      accent: "text-cyan-300",
    },
  ];

  if (selectedWorkloadId) {
    quickButtons.push(
      { id: "xray-fit", label: "X-Ray: Fit", accent: "text-emerald-300" },
      {
        id: "xray-nearmiss",
        label: "X-Ray: Near-Miss",
        accent: "text-violet-300",
      }
    );
  }

  return (
    <div className="shrink-0 border-b border-slate-800/90 bg-panel-900/90 px-3.5 py-2 space-y-2">
      {/* Row 1: Search + Dropdowns + Sort + Count */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 flex-1 min-w-[260px]">
          {/* Search Input */}
          <div className="relative flex-1 min-w-[180px] max-w-xs">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-slate-500" />
            <input
              type="text"
              value={filters.search}
              onChange={(e) =>
                clusterStore.updateFilters({ search: e.target.value })
              }
              placeholder="Search node, rack, workload, pod..."
              aria-label="Search nodes"
              className="w-full rounded-md border border-slate-800 bg-panel-950 pl-8 pr-7 py-1 text-xs font-mono text-slate-200 placeholder:text-slate-500 focus:border-cyan-500/60 focus:outline-none"
            />
            {filters.search && (
              <button
                type="button"
                onClick={() => clusterStore.updateFilters({ search: "" })}
                className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-300"
              >
                <X className="h-3 w-3" />
              </button>
            )}
          </div>

          {/* GPU SKU Select */}
          <select
            aria-label="Filter by GPU SKU"
            value={filters.sku}
            onChange={(e) => clusterStore.updateFilters({ sku: e.target.value })}
            className="rounded-md border border-slate-800 bg-panel-950 px-2 py-1 text-[11px] font-mono text-slate-200 focus:border-cyan-500/60 focus:outline-none"
          >
            <option value="all">All GPU SKUs</option>
            {skuBreakdown.map((s) => (
              <option key={s.gpuProduct} value={s.gpuProduct}>
                {shortSkuLabel(s.gpuProduct)} ({s.nodeCount})
              </option>
            ))}
          </select>

          {/* GPU Mode Select */}
          <select
            aria-label="Filter by GPU Mode"
            value={filters.mode}
            onChange={(e) =>
              clusterStore.updateFilters({
                mode: e.target.value as "all" | GpuMode,
              })
            }
            className="rounded-md border border-slate-800 bg-panel-950 px-2 py-1 text-[11px] font-mono text-slate-200 focus:border-cyan-500/60 focus:outline-none"
          >
            <option value="all">All Modes</option>
            <option value="whole">Whole GPU (NVLink)</option>
            <option value="mig">MIG Sliced</option>
            <option value="time-sliced">Shared / Time-Sliced</option>
            <option value="none">CPU-Only Host</option>
          </select>

          {/* Spine Select */}
          <select
            aria-label="Filter by Spine"
            value={filters.spine ?? ""}
            onChange={(e) =>
              clusterStore.focusSpineOrRack(
                e.target.value ? e.target.value : null,
                null
              )
            }
            className="rounded-md border border-slate-800 bg-panel-950 px-2 py-1 text-[11px] font-mono text-slate-200 focus:border-cyan-500/60 focus:outline-none"
          >
            <option value="">All Spines</option>
            {spines.map((sp) => (
              <option key={sp} value={sp}>
                {sp}
              </option>
            ))}
          </select>
        </div>

        {/* Sort + Showing Count */}
        <div className="flex items-center gap-2">
          <select
            aria-label="Sort nodes"
            value={filters.sortBy}
            onChange={(e) =>
              clusterStore.updateFilters({ sortBy: e.target.value as NodeSortBy })
            }
            className="rounded-md border border-slate-800 bg-panel-950 px-2 py-1 text-[11px] font-mono text-slate-300 focus:border-cyan-500/60 focus:outline-none"
          >
            <option value="topology">Sort: Spine / Rack</option>
            <option value="gpu-util-desc">Sort: GPU Util (High → Low)</option>
            <option value="idle-waste-desc">Sort: Idle Waste (High → Low)</option>
            <option value="free-gpu-desc">Sort: Free GPUs (High → Low)</option>
            <option value="cpu-util-desc">Sort: CPU Util (High → Low)</option>
          </select>

          <span className="font-mono text-[11px] text-slate-400 tabular-nums whitespace-nowrap">
            <span className="text-slate-100 font-semibold">
              {filteredCount.toLocaleString()}
            </span>
            /{totalNodes.toLocaleString()} nodes
          </span>
        </div>
      </div>

      {/* Row 2: Quick State Filter Pills & Active Breadcrumbs */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1">
          <Filter className="h-3 w-3 text-slate-500 mr-0.5" />
          {quickButtons.map((btn) => {
            const active = filters.quickFilter === btn.id;
            return (
              <button
                key={btn.id}
                type="button"
                onClick={() =>
                  clusterStore.updateFilters({ quickFilter: btn.id })
                }
                className={`rounded-md px-2 py-0.5 font-mono text-[10px] transition flex items-center gap-1 border ${
                  active
                    ? "bg-cyan-500/20 text-cyan-200 border-cyan-400/50 font-semibold"
                    : "bg-panel-950 text-slate-400 hover:text-slate-200 border-slate-800"
                }`}
              >
                <span className={active ? "text-cyan-200" : btn.accent}>
                  {btn.label}
                </span>
                {btn.count !== undefined && (
                  <span className="rounded bg-slate-900 px-1 text-[9px] text-slate-400 tabular-nums">
                    {btn.count}
                  </span>
                )}
              </button>
            );
          })}
        </div>

        {/* Active Topology / XRay Breadcrumbs + Clear All */}
        <div className="flex flex-wrap items-center gap-1.5">
          {filters.rack && (
            <span className="inline-flex items-center gap-1 rounded bg-sky-500/15 border border-sky-400/35 px-2 py-0.5 font-mono text-[10px] text-sky-200">
              Rack: {filters.rack}
              <button
                type="button"
                onClick={() =>
                  clusterStore.focusSpineOrRack(filters.spine, null)
                }
              >
                <X className="h-2.5 w-2.5" />
              </button>
            </span>
          )}

          {filters.xrayCode && (
            <span className="inline-flex items-center gap-1 rounded bg-violet-500/20 border border-violet-400/40 px-2 py-0.5 font-mono text-[10px] text-violet-200">
              X-Ray: {NODE_FIT_META[filters.xrayCode]?.label ?? filters.xrayCode}
              <button
                type="button"
                onClick={() => clusterStore.filterByXRayCode(null)}
              >
                <X className="h-2.5 w-2.5" />
              </button>
            </span>
          )}

          {hasActiveFilter && (
            <button
              type="button"
              onClick={() => clusterStore.resetFilters()}
              className="inline-flex items-center gap-1 rounded bg-slate-800 hover:bg-slate-700 border border-slate-700 px-2 py-0.5 font-mono text-[10px] text-slate-200 transition"
            >
              <RotateCcw className="h-2.5 w-2.5" />
              Reset Filters
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
