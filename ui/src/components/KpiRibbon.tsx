import {
  AlertOctagon,
  Cpu,
  DollarSign,
  Flame,
  Gauge,
  Layers,
  Server,
  Zap,
} from "lucide-react";
import { clusterStore, useClusterStore } from "../store/clusterStore";
import { formatPct, shortSkuLabel } from "../utils/format";

export function KpiRibbon() {
  const m = useClusterStore((s) => s.metrics);

  const provisionedPerGpuHr =
    m.totalGpuEquivalents > 0 ? m.totalHourlyCostUsd / m.totalGpuEquivalents : 0;

  const effectiveUtilizedGpus =
    (m.totalGpuEquivalents * Math.max(0, m.gpuComputeUtilPct)) / 100;

  const effectivePerGpuHr =
    effectiveUtilizedGpus >= 0.5
      ? m.totalHourlyCostUsd / effectiveUtilizedGpus
      : m.totalGpuEquivalents > 0
        ? m.totalHourlyCostUsd / 0.5
        : 0;

  const costInflationMultiple =
    provisionedPerGpuHr > 0 ? effectivePerGpuHr / provisionedPerGpuHr : 1;

  return (
    <section
      aria-label="Cluster Effectiveness & Fragmentation KPIs"
      className="shrink-0 grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-2 px-3.5 py-2 border-b border-slate-800/90 bg-panel-900/60"
    >
      {/* 1. Fleet Inventory & SKU Breakdown */}
      <div className="rounded-lg border border-slate-800/90 bg-panel-950/90 px-3 py-2 flex flex-col justify-between">
        <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-slate-400">
          <span className="flex items-center gap-1">
            <Server className="h-3 w-3 text-cyan-400" />
            Fleet Capacity
          </span>
          <span className="text-slate-500">
            {m.gpuNodeCount} GPU · {m.cpuOnlyNodeCount} CPU
          </span>
        </div>

        <div className="mt-1 flex items-baseline justify-between gap-2">
          <div>
            <span className="font-mono text-lg font-bold tabular-nums text-slate-100">
              {m.nodeCount.toLocaleString()}
            </span>
            <span className="ml-1 text-[11px] text-slate-400">nodes</span>
          </div>
          <div className="text-right">
            <span className="font-mono text-sm font-semibold tabular-nums text-cyan-300">
              {Math.round(m.totalGpuEquivalents).toLocaleString()}
            </span>
            <span className="ml-1 text-[11px] text-slate-400">GPUs</span>
          </div>
        </div>

        <div className="mt-1.5 flex items-center gap-1 overflow-x-auto no-scrollbar text-[10px] font-mono text-slate-400">
          {m.skuBreakdown.length > 0 ? (
            m.skuBreakdown
              .filter((s) => s.gpuProduct !== "NONE")
              .slice(0, 4)
              .map((s) => (
                <button
                  key={s.gpuProduct}
                  type="button"
                  onClick={() =>
                    clusterStore.updateFilters({
                      sku: s.gpuProduct,
                    })
                  }
                  title={`Filter to ${s.gpuProduct}: ${s.allocatedGpus}/${s.totalGpus} allocated (${s.computeUtilPct}% compute)`}
                  className="rounded bg-slate-900 hover:bg-slate-800 border border-slate-800 px-1.5 py-0.5 text-[9px] text-slate-300 whitespace-nowrap transition"
                >
                  {shortSkuLabel(s.gpuProduct).split("-")[0]}:{Math.round(s.totalGpus)}
                </button>
              ))
          ) : (
            <span className="text-slate-600">Awaiting telemetry...</span>
          )}
        </div>
      </div>

      {/* 2. GPU Allocated % vs Actual Compute Utilized % (Over-reservation contrast) */}
      <div className="rounded-lg border border-slate-800/90 bg-panel-950/90 px-3 py-2 flex flex-col justify-between">
        <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-slate-400">
          <span className="flex items-center gap-1">
            <Zap className="h-3 w-3 text-emerald-400" />
            GPU Alloc vs. Real Util
          </span>
          <span
            className={`font-semibold ${
              m.idleAllocatedWastePct > 20 ? "text-rose-400" : "text-amber-300"
            }`}
            title="Allocated GPU % minus Actual Compute Utilized %"
          >
            Waste {formatPct(m.idleAllocatedWastePct, 0)}
          </span>
        </div>

        <div className="mt-1 flex items-baseline justify-between">
          <div title="Allocated GPU Capacity % (Reserved by K8s Pods)">
            <span className="text-[10px] font-mono text-slate-400 mr-1">Alloc</span>
            <span className="font-mono text-base font-bold tabular-nums text-sky-300">
              {formatPct(m.gpuAllocationPct)}
            </span>
          </div>
          <div title="Actual Live GPU Compute Utilization %">
            <span className="text-[10px] font-mono text-slate-400 mr-1">Util</span>
            <span className="font-mono text-lg font-bold tabular-nums text-emerald-400">
              {formatPct(m.gpuComputeUtilPct)}
            </span>
          </div>
        </div>

        {/* Dual-layer contrasting bar: Outer Sky frame = Allocated, Inner Emerald = Actual Compute, Hatched Rose = Idle Hoarded Gap */}
        <div className="mt-1.5 space-y-1">
          <div className="relative h-2.5 w-full rounded bg-slate-900 border border-slate-800 overflow-hidden">
            {/* Allocated Footprint */}
            <div
              className="absolute inset-y-0 left-0 bg-rose-500/25 border-r border-sky-400/80 transition-all duration-300"
              style={{ width: `${Math.min(100, Math.max(0, m.gpuAllocationPct))}%` }}
              title={`Allocated: ${formatPct(m.gpuAllocationPct)}`}
            />
            {/* Actual Compute Utilized */}
            <div
              className="absolute inset-y-0 left-0 bg-gradient-to-r from-emerald-500 to-cyan-400 transition-all duration-300"
              style={{ width: `${Math.min(100, Math.max(0, m.gpuComputeUtilPct))}%` }}
              title={`Actual Compute: ${formatPct(m.gpuComputeUtilPct)}`}
            />
          </div>
          <div className="flex items-center justify-between text-[10px] font-mono text-slate-400">
            <span>VRAM {formatPct(m.gpuVramUtilPct, 0)}</span>
            <button
              type="button"
              onClick={() => clusterStore.updateFilters({ quickFilter: "idle-hoarded" })}
              className="text-rose-300 hover:underline"
              title="Click to filter nodes with idle-hoarded GPUs (<15% compute)"
            >
              {Math.round(m.idleHoardedGpus)} idle-hoarded
            </button>
          </div>
        </div>
      </div>

      {/* 3. Host CPU & RAM Allocated vs Utilized */}
      <div className="rounded-lg border border-slate-800/90 bg-panel-950/90 px-3 py-2 flex flex-col justify-between">
        <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-slate-400">
          <span className="flex items-center gap-1">
            <Cpu className="h-3 w-3 text-sky-400" />
            Host CPU &amp; RAM
          </span>
          <span className="text-slate-500">Alloc / Util</span>
        </div>

        <div className="mt-1.5 space-y-1.5">
          {/* CPU Row */}
          <div>
            <div className="flex justify-between text-[11px] font-mono tabular-nums">
              <span className="text-slate-300">CPU</span>
              <span>
                <span className="text-sky-300">{formatPct(m.cpuAllocationPct, 0)}</span>
                <span className="text-slate-600 mx-1">/</span>
                <span className="text-cyan-300 font-semibold">
                  {formatPct(m.cpuUtilPct, 0)}
                </span>
              </span>
            </div>
            <div className="relative mt-0.5 h-1.5 w-full rounded bg-slate-900 overflow-hidden">
              <div
                className="absolute inset-y-0 left-0 bg-sky-500/30 border-r border-sky-400"
                style={{ width: `${Math.min(100, m.cpuAllocationPct)}%` }}
              />
              <div
                className="absolute inset-y-0 left-0 bg-cyan-400"
                style={{ width: `${Math.min(100, m.cpuUtilPct)}%` }}
              />
            </div>
          </div>

          {/* RAM Row */}
          <div>
            <div className="flex justify-between text-[11px] font-mono tabular-nums">
              <span className="text-slate-300">RAM</span>
              <span>
                <span className="text-indigo-300">{formatPct(m.ramAllocationPct, 0)}</span>
                <span className="text-slate-600 mx-1">/</span>
                <span className="text-violet-300 font-semibold">
                  {formatPct(m.ramUtilPct, 0)}
                </span>
              </span>
            </div>
            <div className="relative mt-0.5 h-1.5 w-full rounded bg-slate-900 overflow-hidden">
              <div
                className="absolute inset-y-0 left-0 bg-indigo-500/30 border-r border-indigo-400"
                style={{ width: `${Math.min(100, m.ramAllocationPct)}%` }}
              />
              <div
                className="absolute inset-y-0 left-0 bg-violet-400"
                style={{ width: `${Math.min(100, m.ramUtilPct)}%` }}
              />
            </div>
          </div>
        </div>
      </div>

      {/* 4. FGD Fragmentation Score (Phi) & Stranded GPUs */}
      <div className="rounded-lg border border-slate-800/90 bg-panel-950/90 px-3 py-2 flex flex-col justify-between">
        <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-slate-400">
          <span className="flex items-center gap-1">
            <Flame className="h-3 w-3 text-amber-400" />
            FGD Frag (Φ) &amp; Stranded
          </span>
          <span className="text-slate-500 tabular-nums">
            Free: {Math.round(m.freeGpuEquivalents)}
          </span>
        </div>

        <div className="mt-1 flex items-baseline justify-between gap-2">
          <button
            type="button"
            onClick={() => clusterStore.updateFilters({ quickFilter: "fragmented" })}
            className="text-left group"
            title="FGD Fragmentation Index Φ (% of free GPUs unusable for multi-GPU / target pods). Click to filter fragmented nodes."
          >
            <span className="text-[10px] font-mono text-slate-400 mr-1">Φ</span>
            <span
              className={`font-mono text-lg font-bold tabular-nums group-hover:underline ${
                m.fragmentationIndexPct >= 50
                  ? "text-amber-400"
                  : m.fragmentationIndexPct >= 25
                    ? "text-yellow-300"
                    : "text-emerald-300"
              }`}
            >
              {formatPct(m.fragmentationIndexPct)}
            </span>
          </button>

          <button
            type="button"
            onClick={() => clusterStore.updateFilters({ quickFilter: "stranded" })}
            className="text-right group"
            title="Free GPUs stranded on hosts with <4 free vCPU or <16 GiB free RAM. Click to filter stranded nodes."
          >
            <span
              className={`font-mono text-base font-bold tabular-nums group-hover:underline ${
                m.strandedGpus > 0 ? "text-rose-400" : "text-slate-300"
              }`}
            >
              {m.strandedGpus.toFixed(1)}
            </span>
            <span className="ml-1 text-[10px] font-mono text-rose-300/90">stranded</span>
          </button>
        </div>

        <div className="mt-1.5 space-y-1">
          <div className="h-2 w-full rounded bg-slate-900 border border-slate-800 overflow-hidden">
            <div
              className={`h-full transition-all duration-300 ${
                m.fragmentationIndexPct >= 50
                  ? "bg-gradient-to-r from-amber-500 to-rose-500"
                  : "bg-amber-400"
              }`}
              style={{ width: `${Math.min(100, Math.max(0, m.fragmentationIndexPct))}%` }}
            />
          </div>
          <div className="flex justify-between text-[10px] font-mono text-slate-400 tabular-nums">
            <span>F_exp: {m.expectedFragmentedGpus.toFixed(1)} GPUs</span>
            <span className="text-rose-300/90">CPU/RAM blocked</span>
          </div>
        </div>
      </div>

      {/* 5. Scheduler & Pod Queue Counters */}
      <div className="rounded-lg border border-slate-800/90 bg-panel-950/90 px-3 py-2 flex flex-col justify-between">
        <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-slate-400">
          <span className="flex items-center gap-1">
            <Layers className="h-3 w-3 text-violet-400" />
            Pod Scheduling Queue
          </span>
          {m.unschedulablePods > 0 && (
            <span className="inline-flex items-center gap-0.5 text-rose-400 font-semibold">
              <AlertOctagon className="h-3 w-3" />
              Blocked
            </span>
          )}
        </div>

        <div className="mt-1 grid grid-cols-3 gap-1 text-center">
          <div className="rounded bg-emerald-500/10 border border-emerald-500/25 py-1 px-1">
            <div className="font-mono text-sm font-bold tabular-nums text-emerald-300">
              {m.runningPods.toLocaleString()}
            </div>
            <div className="text-[9px] font-mono uppercase text-emerald-400/80">Run</div>
          </div>
          <div className="rounded bg-cyan-500/10 border border-cyan-500/25 py-1 px-1">
            <div className="font-mono text-sm font-bold tabular-nums text-cyan-300">
              {m.pendingPods.toLocaleString()}
            </div>
            <div className="text-[9px] font-mono uppercase text-cyan-400/80">Gang/Q</div>
          </div>
          <div className="rounded bg-rose-500/15 border border-rose-500/35 py-1 px-1">
            <div className="font-mono text-sm font-bold tabular-nums text-rose-300">
              {m.unschedulablePods.toLocaleString()}
            </div>
            <div className="text-[9px] font-mono uppercase text-rose-400/90">Unsched</div>
          </div>
        </div>

        <div className="mt-1 flex items-center justify-between text-[10px] font-mono text-slate-400">
          <span>Goodput Score</span>
          <span className="text-emerald-300 font-semibold tabular-nums">
            <Gauge className="inline h-3 w-3 mr-0.5 -mt-0.5" />
            {m.effectiveGoodputScore.toFixed(0)}/100
          </span>
        </div>
      </div>

      {/* 6. Provisioned vs Effective $/GPU-hr Efficiency */}
      <div className="rounded-lg border border-slate-800/90 bg-panel-950/90 px-3 py-2 flex flex-col justify-between">
        <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-slate-400">
          <span className="flex items-center gap-1">
            <DollarSign className="h-3 w-3 text-emerald-400" />
            $/GPU-hr Efficiency
          </span>
          <span className="text-slate-400 tabular-nums">
            ${Math.round(m.totalHourlyCostUsd).toLocaleString()}/hr
          </span>
        </div>

        <div className="mt-1 flex items-baseline justify-between gap-2">
          <div title="Provisioned hardware cost per physical GPU-equivalent hour">
            <div className="text-[9px] font-mono uppercase text-slate-500">Provisioned</div>
            <div className="font-mono text-sm font-semibold tabular-nums text-slate-200">
              ${provisionedPerGpuHr.toFixed(2)}
              <span className="text-[10px] text-slate-500">/h</span>
            </div>
          </div>

          <div
            className="text-right"
            title="Effective cost per actually-utilized 100%-compute GPU hour (penalized by unscheduled capacity & idle hoarding)"
          >
            <div className="text-[9px] font-mono uppercase text-slate-500">Effective</div>
            <div
              className={`font-mono text-base font-bold tabular-nums ${
                costInflationMultiple > 2.2
                  ? "text-rose-400"
                  : costInflationMultiple > 1.5
                    ? "text-amber-300"
                    : "text-emerald-300"
              }`}
            >
              ${effectivePerGpuHr.toFixed(2)}
              <span className="text-[10px] opacity-75">/h</span>
            </div>
          </div>
        </div>

        <div className="mt-1 flex items-center justify-between text-[10px] font-mono">
          <span className="text-slate-500">Realized Multiplier</span>
          <span
            className={`rounded px-1.5 py-0.5 text-[10px] font-semibold tabular-nums ${
              costInflationMultiple > 2.2
                ? "bg-rose-500/15 text-rose-300 border border-rose-500/30"
                : "bg-slate-800 text-slate-300"
            }`}
          >
            {costInflationMultiple.toFixed(2)}× list
          </span>
        </div>
      </div>
    </section>
  );
}
