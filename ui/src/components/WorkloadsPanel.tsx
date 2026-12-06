import {
  AlertCircle,
  CheckCircle2,
  Clock,
  Crosshair,
  Loader2,
  Search,
  Users,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";
import { clusterStore, useClusterStore } from "../store/clusterStore";
import type {
  FailureCategory,
  NodeFitCode,
  WorkloadItem,
  WorkloadPhase,
} from "../types/cluster";
import {
  FAILURE_CATEGORY_META,
  formatGiB,
  formatGpuResourceShort,
  formatWaitDuration,
  NODE_FIT_META,
  shortSkuLabel,
} from "../utils/format";
import { EvictWorkloadButton, KueueQuotaStrip, WorkloadSchedulingBadges } from "./WorkloadScheduling";
import { AddWorkload } from "./AddWorkload";

export function WorkloadsPanel() {
  const workloads = useClusterStore((s) => s.workloads);
  const timestampMs = useClusterStore((s) => s.timestampMs);
  const unschedulableByCategory = useClusterStore(
    (s) => s.metrics.unschedulableByCategory
  );

  const selectedWorkloadId = useClusterStore((s) => s.selectedWorkloadId);
  const diagnosis = useClusterStore((s) => s.diagnosis);
  const diagnosisLoading = useClusterStore((s) => s.diagnosisLoading);
  const diagnosisError = useClusterStore((s) => s.diagnosisError);
  const activeXrayCodeFilter = useClusterStore((s) => s.filters.xrayCode);

  const [activeTab, setActiveTab] = useState<WorkloadPhase | "Blocked" | "All">(
    "Blocked"
  );
  const [categoryFilter, setCategoryFilter] = useState<FailureCategory | "ALL">(
    "ALL"
  );
  const [search, setSearch] = useState("");

  const tabCounts = useMemo(() => {
    let unsched = 0;
    let pending = 0;
    let running = 0;
    for (let i = 0; i < workloads.length; i++) {
      const p = workloads[i].phase;
      if (p === "Unschedulable") unsched++;
      else if (p === "Pending") pending++;
      else running++;
    }
    return {
      blocked: unsched + pending,
      unsched,
      pending,
      running,
    };
  }, [workloads]);

  // Failure breakdown entries from metrics or derived from workloads
  const categoryBreakdown = useMemo(() => {
    const counts = new Map<FailureCategory, number>();
    const entries = Object.entries(unschedulableByCategory);
    if (entries.length > 0) {
      for (const [cat, cnt] of entries) {
        if (cnt > 0 && cat !== "NONE") {
          counts.set(cat as FailureCategory, cnt);
        }
      }
    } else {
      for (let i = 0; i < workloads.length; i++) {
        const w = workloads[i];
        if (w.phase !== "Running" && w.failureCategory !== "NONE") {
          counts.set(
            w.failureCategory,
            (counts.get(w.failureCategory) ?? 0) + 1
          );
        }
      }
    }
    return Array.from(counts.entries()).sort((a, b) => b[1] - a[1]);
  }, [unschedulableByCategory, workloads]);

  const totalBlockedCategories = categoryBreakdown.reduce(
    (acc, [, c]) => acc + c,
    0
  );

  const visibleWorkloads = useMemo(() => {
    const q = search.trim().toLowerCase();
    return workloads.filter((w) => {
      if (activeTab === "All") {
        // no phase filter
      } else if (activeTab === "Blocked") {
        if (w.phase !== "Unschedulable" && w.phase !== "Pending") return false;
      } else if (w.phase !== activeTab) {
        return false;
      }

      if (categoryFilter !== "ALL" && w.failureCategory !== categoryFilter) {
        return false;
      }

      if (q) {
        return (
          w.workloadId.toLowerCase().includes(q) ||
          w.workloadType.toLowerCase().includes(q) ||
          w.failureCategory.toLowerCase().includes(q) ||
          (w.targetGpuSku && w.targetGpuSku.toLowerCase().includes(q)) ||
          (w.gangId && w.gangId.toLowerCase().includes(q))
        );
      }
      return true;
    });
  }, [workloads, activeTab, categoryFilter, search]);

  return (
    <aside
      aria-label="Workload Queue & X-Ray Diagnostics"
      className="w-full lg:w-[390px] xl:w-[430px] shrink-0 border-t lg:border-t-0 lg:border-l border-slate-800/90 bg-panel-900/95 flex flex-col min-h-0"
    >
      {/* Panel Header */}
      <div className="shrink-0 border-b border-slate-800/90 px-3.5 py-2.5 space-y-2">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-1.5">
            <Crosshair className="h-4 w-4 text-violet-400" />
            <h2 className="font-mono text-xs font-bold uppercase tracking-wider text-slate-100">
              Workloads &amp; X-Ray Diagnostics
            </h2>
          </div>
          <AddWorkload />
        </div>

        <KueueQuotaStrip />

        {/* Phase Tabs: All Blocked | Unschedulable | Pending (Gang) | Running */}
        <div className="grid grid-cols-5 gap-1 rounded-lg border border-slate-800 bg-panel-950 p-0.5 font-mono text-[10px]">
          <button
            type="button"
            onClick={() => setActiveTab("All")}
            className={`rounded py-1 px-1.5 transition text-center ${
              activeTab === "All"
                ? "bg-slate-800 text-white font-semibold"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            All ({workloads.length})
          </button>
          <button
            type="button"
            onClick={() => setActiveTab("Blocked")}
            className={`rounded py-1 px-1.5 transition text-center ${
              activeTab === "Blocked"
                ? "bg-slate-800 text-white font-semibold"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            Blocked ({tabCounts.blocked})
          </button>
          <button
            type="button"
            onClick={() => setActiveTab("Unschedulable")}
            className={`rounded py-1 px-1.5 transition text-center ${
              activeTab === "Unschedulable"
                ? "bg-rose-500/25 text-rose-200 border border-rose-500/40 font-semibold"
                : "text-slate-400 hover:text-rose-200"
            }`}
          >
            Unsched ({tabCounts.unsched})
          </button>
          <button
            type="button"
            onClick={() => setActiveTab("Pending")}
            className={`rounded py-1 px-1.5 transition text-center ${
              activeTab === "Pending"
                ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/40 font-semibold"
                : "text-slate-400 hover:text-cyan-200"
            }`}
          >
            Pending ({tabCounts.pending})
          </button>
          <button
            type="button"
            onClick={() => {
              setActiveTab("Running");
              setCategoryFilter("ALL");
            }}
            className={`rounded py-1 px-1.5 transition text-center ${
              activeTab === "Running"
                ? "bg-emerald-500/20 text-emerald-200 border border-emerald-500/40 font-semibold"
                : "text-slate-400 hover:text-emerald-200"
            }`}
          >
            Run ({tabCounts.running})
          </button>
        </div>

        {/* Visual Unschedulable / Pending Failure Reason Breakdown Bar */}
        {categoryBreakdown.length > 0 && activeTab !== "Running" && (
          <div className="space-y-1.5 pt-0.5">
            <div className="flex h-2 w-full rounded-full overflow-hidden bg-slate-950 border border-slate-800">
              {categoryBreakdown.map(([cat, count]) => {
                const meta = FAILURE_CATEGORY_META[cat];
                const widthPct =
                  totalBlockedCategories > 0
                    ? (count / totalBlockedCategories) * 100
                    : 0;
                return (
                  <div
                    key={cat}
                    onClick={() =>
                      setCategoryFilter((prev) => (prev === cat ? "ALL" : cat))
                    }
                    title={`${meta?.label ?? cat}: ${count} workload(s) — click to filter`}
                    style={{ width: `${widthPct}%` }}
                    className={`${
                      meta?.barColor ?? "bg-slate-500"
                    } cursor-pointer hover:brightness-125 transition`}
                  />
                );
              })}
            </div>

            <div className="flex flex-wrap gap-1">
              {categoryFilter !== "ALL" && (
                <button
                  type="button"
                  onClick={() => setCategoryFilter("ALL")}
                  className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[9px] text-slate-200 border border-slate-700"
                >
                  All Reasons
                </button>
              )}
              {categoryBreakdown.map(([cat, count]) => {
                const meta = FAILURE_CATEGORY_META[cat];
                const isSelected = categoryFilter === cat;
                return (
                  <button
                    key={cat}
                    type="button"
                    onClick={() =>
                      setCategoryFilter((prev) => (prev === cat ? "ALL" : cat))
                    }
                    className={`rounded border px-1.5 py-0.5 font-mono text-[9.5px] transition flex items-center gap-1 ${
                      isSelected
                        ? meta?.badgeClass ?? "bg-slate-700 text-white"
                        : "bg-panel-950 border-slate-800 text-slate-300 hover:border-slate-700"
                    }`}
                  >
                    <span
                      className="h-1.5 w-1.5 rounded-full"
                      style={{ backgroundColor: meta?.hex ?? "#94a3b8" }}
                    />
                    <span>{meta?.shortLabel ?? cat}</span>
                    <span className="text-slate-400 tabular-nums">{count}</span>
                  </button>
                );
              })}
            </div>
          </div>
        )}

        {/* Search Workloads */}
        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 h-3 w-3 text-slate-500" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter workloads by ID, SKU, gang, reason..."
            aria-label="Filter workloads"
            className="w-full rounded-md border border-slate-800 bg-panel-950 pl-7 pr-6 py-1 font-mono text-[11px] text-slate-200 placeholder:text-slate-500 focus:border-violet-500/60 focus:outline-none"
          />
          {search && (
            <button
              type="button"
              onClick={() => setSearch("")}
              className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-500 hover:text-slate-300"
            >
              <X className="h-3 w-3" />
            </button>
          )}
        </div>
      </div>

      {/* Active X-Ray Diagnosis Overlay Card */}
      {selectedWorkloadId && (
        <div className="shrink-0 border-b border-violet-500/40 bg-violet-950/25 px-3.5 py-2.5 space-y-2">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <div className="flex items-center gap-1.5 font-mono text-[11px] font-bold text-violet-200">
                <Crosshair className="h-3.5 w-3.5 text-violet-400 shrink-0 animate-pulse" />
                <span className="truncate">X-Ray: {selectedWorkloadId}</span>
              </div>
              {diagnosisLoading && (
                <div className="mt-1 flex items-center gap-1.5 font-mono text-[10px] text-slate-300">
                  <Loader2 className="h-3 w-3 animate-spin text-violet-400" />
                  Evaluating per-node fit across cluster...
                </div>
              )}
              {diagnosisError && (
                <div className="mt-1 font-mono text-[10px] text-rose-300">
                  {diagnosisError}
                </div>
              )}
              {diagnosis && !diagnosisLoading && (
                <p className="mt-1 font-mono text-[10.5px] text-slate-200 leading-snug">
                  {diagnosis.headline}
                </p>
              )}
            </div>

            <button
              type="button"
              onClick={() => void clusterStore.selectWorkloadForXRay(null)}
              className="shrink-0 rounded border border-violet-400/40 bg-violet-500/20 hover:bg-violet-500/35 px-2 py-0.5 font-mono text-[10px] text-violet-100 transition"
            >
              Clear X-Ray
            </button>
          </div>

          {/* Clickable Per-Node Fit / Rejection Chips */}
          {diagnosis && !diagnosisLoading && (
            <div className="flex flex-wrap gap-1 pt-0.5">
              <button
                type="button"
                onClick={() => clusterStore.filterByXRayCode("FIT")}
                className={`rounded border px-1.5 py-0.5 font-mono text-[9.5px] transition ${
                  activeXrayCodeFilter === "FIT"
                    ? "bg-emerald-500/30 border-emerald-400 text-emerald-100 font-semibold"
                    : "bg-emerald-500/15 border-emerald-500/35 text-emerald-300 hover:bg-emerald-500/25"
                }`}
              >
                FIT: {diagnosis.fitNodeCount}
              </button>
              {Object.entries(diagnosis.rejectedByCode)
                .filter(([, cnt]) => cnt > 0)
                .sort((a, b) => b[1] - a[1])
                .map(([code, cnt]) => {
                  const fitCode = code as NodeFitCode;
                  const meta = NODE_FIT_META[fitCode];
                  const selected = activeXrayCodeFilter === fitCode;
                  return (
                    <button
                      key={code}
                      type="button"
                      onClick={() => clusterStore.filterByXRayCode(fitCode)}
                      title="Click to filter Node Grid to hosts rejected with this reason"
                      className={`rounded border px-1.5 py-0.5 font-mono text-[9.5px] transition ${
                        selected
                          ? "ring-1 ring-white font-semibold " +
                            (meta?.badgeClass ?? "")
                          : meta?.badgeClass ??
                            "bg-slate-800 border-slate-700 text-slate-300"
                      }`}
                    >
                      {meta?.label ?? code}: {cnt}
                    </button>
                  );
                })}
            </div>
          )}
        </div>
      )}

      {/* Scrollable Workload Cards List */}
      <div className="flex-1 overflow-y-auto p-3 space-y-2 min-h-0">
        {visibleWorkloads.length === 0 ? (
          <div className="py-10 text-center font-mono text-xs text-slate-500">
            No workloads match the selected tab/filter.
          </div>
        ) : (
          visibleWorkloads.map((wl) => (
            <WorkloadCard
              key={wl.workloadId}
              workload={wl}
              nowMs={timestampMs}
              isSelected={selectedWorkloadId === wl.workloadId}
              onToggleXRay={() =>
                void clusterStore.selectWorkloadForXRay(wl.workloadId)
              }
            />
          ))
        )}
      </div>
    </aside>
  );
}

function WorkloadCard({
  workload,
  nowMs,
  isSelected,
  onToggleXRay,
}: {
  workload: WorkloadItem;
  nowMs: number;
  isSelected: boolean;
  onToggleXRay: () => void;
}) {
  const failMeta =
    FAILURE_CATEGORY_META[workload.failureCategory] ??
    FAILURE_CATEGORY_META.NONE;

  const priorityColors: Record<string, string> = {
    critical: "text-rose-300 border-rose-500/35 bg-rose-500/10",
    high: "text-amber-300 border-amber-500/35 bg-amber-500/10",
    normal: "text-slate-300 border-slate-700 bg-slate-800/70",
    "spot-opportunistic": "text-sky-300 border-sky-500/30 bg-sky-500/10",
  };

  return (
    <div
      data-testid={`workload-card-${workload.workloadId}`}
      onClick={onToggleXRay}
      className={`rounded-lg border p-2.5 transition cursor-pointer font-mono space-y-1.5 ${
        isSelected
          ? "border-violet-400 bg-violet-950/25 ring-1 ring-violet-400/50 shadow-md"
          : "border-slate-800/90 bg-panel-950/90 hover:border-slate-700"
      }`}
    >
      {/* Top Row: ID + Failure Category / Running Badge */}
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            {workload.phase === "Unschedulable" ? (
              <AlertCircle className="h-3.5 w-3.5 text-rose-400 shrink-0" />
            ) : workload.phase === "Pending" ? (
              <Clock className="h-3.5 w-3.5 text-cyan-400 shrink-0" />
            ) : (
              <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400 shrink-0" />
            )}
            <span className="text-xs font-bold text-slate-100 truncate">
              {workload.workloadId}
            </span>
          </div>
          <div className="mt-0.5 flex flex-wrap items-center gap-1 text-[10px] text-slate-400">
            <span>{workload.workloadType}</span>
            <span>·</span>
            <span
              className={`rounded border px-1 py-0.2 text-[9px] ${
                priorityColors[workload.priorityClass] ?? priorityColors.normal
              }`}
            >
              {workload.priorityClass}
            </span>
            <span>·</span>
            <span className="text-slate-500">
              {formatWaitDuration(nowMs, workload.createdAtEpochMs)}
            </span>
            <WorkloadSchedulingBadges workload={workload} />
          </div>
        </div>

        <div className="flex shrink-0 flex-col items-end gap-1">
          <span
            className={`rounded border px-1.5 py-0.5 text-[9.5px] font-semibold ${failMeta.badgeClass}`}
          >
            {workload.phase === "Running" ? "Running" : failMeta.shortLabel}
          </span>
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              clusterStore.openYaml({ kind: "workload", name: workload.workloadId });
            }}
            className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[9px] text-amber-200 hover:bg-amber-500/20"
          >
            {"{ }"} YAML
          </button>
          <EvictWorkloadButton workload={workload} />
        </div>
      </div>

      {/* Resource Request Strip */}
      <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-slate-200 bg-panel-900/90 rounded border border-slate-800/80 px-2 py-1">
        <span className="font-semibold text-cyan-300">
          {formatGpuResourceShort(
            workload.gpuResourceName,
            workload.perPodGpuRequest
          )}
        </span>
        {workload.targetGpuSku && (
          <span className="rounded bg-slate-800 px-1 text-[9.5px] text-fuchsia-300">
            {shortSkuLabel(workload.targetGpuSku)}
          </span>
        )}
        {workload.nvlinkContiguous && (
          <span className="rounded bg-violet-500/15 border border-violet-500/30 px-1 text-[9px] text-violet-300">
            NVLink-Contig
          </span>
        )}
        {workload.requiredRackTopology && (
          <span className="rounded bg-yellow-500/15 border border-yellow-500/30 px-1 text-[9px] text-yellow-200">
            Single-Rack
          </span>
        )}
        <span className="text-slate-500">|</span>
        <span className="text-slate-300">{workload.perPodCpuCores}c</span>
        <span className="text-slate-300">{formatGiB(workload.perPodRamMiB)}</span>
        <span className="ml-auto text-slate-400 tabular-nums">
          ×{workload.totalPods} pod{workload.totalPods !== 1 ? "s" : ""}
        </span>
      </div>

      {/* Gang Quorum / Pod Replica Status Bar */}
      {(workload.isGang || workload.totalPods > 1) && (
        <div className="space-y-1">
          <div className="flex items-center justify-between text-[10px]">
            <span className="inline-flex items-center gap-1 text-slate-300">
              <Users className="h-3 w-3 text-cyan-400" />
              {workload.isGang && workload.schedulerStrategy !== "raw"
                ? `Gang Quorum (${workload.gangId ?? "all-or-nothing"})`
                : "Pod Replicas"}
            </span>
            <span className="tabular-nums text-slate-300">
              <span className="text-emerald-300 font-semibold">
                {workload.runningPods}
              </span>
              /{workload.totalPods} ready
              {workload.pendingPods > 0 && (
                <span className="text-cyan-300 ml-1">
                  ({workload.pendingPods} pending)
                </span>
              )}
              {workload.unschedulablePods > 0 && (
                <span className="text-rose-300 ml-1">
                  ({workload.unschedulablePods} blocked)
                </span>
              )}
            </span>
          </div>
          <div className="flex h-1.5 w-full rounded bg-slate-900 overflow-hidden">
            <div
              className="bg-emerald-400"
              style={{
                width: `${
                  (workload.runningPods / Math.max(1, workload.totalPods)) * 100
                }%`,
              }}
            />
            <div
              className="bg-cyan-400"
              style={{
                width: `${
                  (workload.pendingPods / Math.max(1, workload.totalPods)) * 100
                }%`,
              }}
            />
            <div
              className="bg-rose-500"
              style={{
                width: `${
                  (workload.unschedulablePods /
                    Math.max(1, workload.totalPods)) *
                  100
                }%`,
              }}
            />
          </div>
        </div>
      )}

      {/* Authentic K8s Scheduler Message */}
      {workload.schedulerMessage && (
        <div className="rounded bg-slate-950/90 border border-slate-800/80 px-2 py-1 text-[9.5px] text-slate-400 line-clamp-2 leading-relaxed">
          {workload.schedulerMessage}
        </div>
      )}
    </div>
  );
}
