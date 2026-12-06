import { useVirtualizer } from "@tanstack/react-virtual";
import { ChevronDown, ChevronRight, Crosshair, FileCode2, Search } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { clusterStore, useClusterStore } from "../store/clusterStore";
import type { FailureCategory, NodeSnapshot, WorkloadItem } from "../types/cluster";
import { FAILURE_CATEGORY_META, formatGiB, shortSkuLabel } from "../utils/format";
import { EvictWorkloadButton, KueueQuotaStrip, WorkloadSchedulingBadges, WorkloadSchedulingDetails } from "./WorkloadScheduling";
import { AddWorkload } from "./AddWorkload";

type PhaseTab = "All" | "Unschedulable" | "Pending" | "Running";
type SortKey = "urgency" | "gpus" | "gap" | "util" | "newest" | "oldest";

interface LiveUtil {
  compute: number;
  vram: number;
  lines: number;
}

const PHASE_RANK = { Unschedulable: 0, Pending: 1, Running: 2 } as const;
const PHASE_BADGE = {
  Unschedulable: "border-rose-500/40 bg-rose-500/15 text-rose-200",
  Pending: "border-cyan-500/40 bg-cyan-500/15 text-cyan-200",
  Running: "border-emerald-500/40 bg-emerald-500/15 text-emerald-200",
} as const;

function totalGpus(w: WorkloadItem): number {
  return w.perPodGpuRequest * w.totalPods;
}

function replicaText(w: WorkloadItem): string {
  const parts = [`${w.runningPods} / ${w.totalPods} running`];
  if (w.pendingPods > 0) parts.push(`${w.pendingPods} pending`);
  if (w.unschedulablePods > 0) parts.push(`${w.unschedulablePods} unschedulable`);
  return parts.join(" · ");
}

// workloadId -> live GPU util aggregated over bound GpuLines (recomputed on 1 Hz ticks).
function aggregateLive(nodes: NodeSnapshot[]): Map<string, LiveUtil> {
  const out = new Map<string, LiveUtil>();
  for (const n of nodes) {
    for (const gl of n.gpuLines) {
      if (!gl.allocated || !gl.workloadId) continue;
      let u = out.get(gl.workloadId);
      if (!u) out.set(gl.workloadId, (u = { compute: 0, vram: 0, lines: 0 }));
      u.compute += gl.computeUtilPct;
      u.vram += gl.vramUtilPct;
      u.lines += 1;
    }
  }
  return out;
}

export function WorkloadsFocusView() {
  const workloads = useClusterStore((s) => s.workloads);
  const nodes = useClusterStore((s) => s.nodes);
  const tickVersion = useClusterStore((s) => s.tickVersion);
  const focusedId = useClusterStore((s) => s.focusedWorkloadId);
  const focusSeq = useClusterStore((s) => s.focusRequestSeq);

  const [tab, setTab] = useState<PhaseTab>("All");
  const [category, setCategory] = useState<FailureCategory | "ALL">("ALL");
  const [type, setType] = useState("all");
  const [priority, setPriority] = useState("all");
  const [sku, setSku] = useState("all");
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<SortKey>("urgency");
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());

  // eslint-disable-next-line react-hooks/exhaustive-deps
  const live = useMemo(() => aggregateLive(nodes), [nodes, tickVersion]);

  const options = useMemo(() => {
    const t = new Set<string>();
    const p = new Set<string>();
    const s = new Set<string>();
    for (const w of workloads) {
      t.add(w.workloadType);
      p.add(w.priorityClass);
      if (w.targetGpuSku) s.add(w.targetGpuSku);
    }
    return { types: [...t].sort(), priorities: [...p].sort(), skus: [...s].sort() };
  }, [workloads]);

  const counts = useMemo(() => {
    const c = { All: workloads.length, Unschedulable: 0, Pending: 0, Running: 0 };
    for (const w of workloads) c[w.phase]++;
    return c;
  }, [workloads]);

  const categoryCounts = useMemo(() => {
    const m = new Map<FailureCategory, number>();
    for (const w of workloads) {
      if (w.phase !== "Running" && w.failureCategory !== "NONE") {
        m.set(w.failureCategory, (m.get(w.failureCategory) ?? 0) + 1);
      }
    }
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
  }, [workloads]);

  const rows = useMemo(() => {
    const q = search.trim().toLowerCase();
    const filtered = workloads.filter((w) => {
      if (tab !== "All" && w.phase !== tab) return false;
      if (category !== "ALL" && w.failureCategory !== category) return false;
      if (type !== "all" && w.workloadType !== type) return false;
      if (priority !== "all" && w.priorityClass !== priority) return false;
      if (sku !== "all" && w.targetGpuSku !== sku) return false;
      if (!q) return true;
      return (
        w.workloadId.toLowerCase().includes(q) ||
        w.gpuResourceName.toLowerCase().includes(q) ||
        (w.targetGpuSku ?? "").toLowerCase().includes(q) ||
        (w.schedulerMessage ?? "").toLowerCase().includes(q) ||
        w.pods.some((p) => p.name.toLowerCase().includes(q) || (p.nodeName ?? "").toLowerCase().includes(q))
      );
    });
    const utilOf = (w: WorkloadItem) => {
      const u = live.get(w.workloadId);
      return u && u.lines ? u.compute / u.lines : Number.POSITIVE_INFINITY;
    };
    const cmp: Record<SortKey, (a: WorkloadItem, b: WorkloadItem) => number> = {
      urgency: (a, b) => PHASE_RANK[a.phase] - PHASE_RANK[b.phase],
      gpus: (a, b) => totalGpus(b) - totalGpus(a),
      gap: (a, b) => b.totalPods - b.runningPods - (a.totalPods - a.runningPods),
      util: (a, b) => utilOf(a) - utilOf(b),
      newest: (a, b) => b.createdAtEpochMs - a.createdAtEpochMs,
      oldest: (a, b) => a.createdAtEpochMs - b.createdAtEpochMs,
    };
    return [...filtered].sort(cmp[sort]);
  }, [workloads, tab, category, type, priority, sku, search, sort, live]);

  const scrollRef = useRef<HTMLDivElement>(null);
  const virt = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 112,
    overscan: 6,
  });

  // "View in Workloads" from the node drawer: reset filters, expand, scroll.
  useEffect(() => {
    if (!focusedId) return;
    setTab("All");
    setCategory("ALL");
    setType("all");
    setPriority("all");
    setSku("all");
    setSearch("");
    setExpanded((prev) => new Set(prev).add(focusedId));
  }, [focusedId, focusSeq]);

  useEffect(() => {
    if (!focusedId) return;
    const idx = rows.findIndex((w) => w.workloadId === focusedId);
    if (idx >= 0) virt.scrollToIndex(idx, { align: "start" });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusSeq, rows.length]);

  const toggle = (id: string) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const select = "rounded border border-slate-800 bg-panel-950 px-1.5 py-1 font-mono text-[10px] text-slate-300";

  return (
    <section aria-label="Workloads Focus View" className="flex-1 min-w-0 min-h-0 flex flex-col">
      <div className="shrink-0 space-y-2 border-b border-slate-800/90 bg-panel-900/95 px-4 py-2.5">
        <KueueQuotaStrip />
        <div className="flex flex-wrap items-center gap-2">
          <div className="flex gap-1 rounded-lg border border-slate-800 bg-panel-950 p-0.5 font-mono text-[11px]">
            {(["All", "Unschedulable", "Pending", "Running"] as PhaseTab[]).map((t) => (
              <button key={t} type="button" onClick={() => setTab(t)} className={`rounded px-2.5 py-1 transition ${tab === t ? "bg-slate-700 text-white font-semibold" : "text-slate-400 hover:text-slate-200"}`}>
                {t} ({counts[t]})
              </button>
            ))}
          </div>
          <div className="flex items-center gap-1.5 rounded border border-slate-800 bg-panel-950 px-2 py-1">
            <Search className="h-3 w-3 text-slate-500" />
            <input value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search workload, pod, node, SKU, message..." className="w-72 bg-transparent font-mono text-[11px] text-slate-200 outline-none" />
          </div>
          <select aria-label="Workload type" value={type} onChange={(e) => setType(e.target.value)} className={select}>
            <option value="all">All types</option>
            {options.types.map((o) => <option key={o} value={o}>{o}</option>)}
          </select>
          <select aria-label="Priority" value={priority} onChange={(e) => setPriority(e.target.value)} className={select}>
            <option value="all">All priorities</option>
            {options.priorities.map((o) => <option key={o} value={o}>{o}</option>)}
          </select>
          <select aria-label="Target SKU" value={sku} onChange={(e) => setSku(e.target.value)} className={select}>
            <option value="all">All SKUs</option>
            {options.skus.map((o) => <option key={o} value={o}>{shortSkuLabel(o)}</option>)}
          </select>
          <select aria-label="Sort" value={sort} onChange={(e) => setSort(e.target.value as SortKey)} className={select}>
            <option value="urgency">Sort: Urgency / phase</option>
            <option value="gpus">Sort: Total GPUs</option>
            <option value="gap">Sort: Replica gap</option>
            <option value="util">Sort: GPU util (low first)</option>
            <option value="newest">Sort: Newest</option>
            <option value="oldest">Sort: Oldest</option>
          </select>
          <AddWorkload />
        </div>
        {categoryCounts.length > 0 && (
          <div className="flex flex-wrap gap-1 font-mono text-[10px]">
            <button type="button" onClick={() => setCategory("ALL")} className={`rounded border px-1.5 py-0.5 ${category === "ALL" ? "border-slate-400 bg-slate-700 text-white" : "border-slate-800 text-slate-400"}`}>
              All reasons
            </button>
            {categoryCounts.map(([cat, n]) => {
              const meta = FAILURE_CATEGORY_META[cat] ?? FAILURE_CATEGORY_META.NONE;
              return (
                <button key={cat} type="button" onClick={() => setCategory(category === cat ? "ALL" : cat)} className={`rounded border px-1.5 py-0.5 ${meta.badgeClass} ${category === cat ? "ring-1 ring-white/50" : ""}`}>
                  {meta.shortLabel} · {n}
                </button>
              );
            })}
          </div>
        )}
      </div>

      <div ref={scrollRef} className="flex-1 min-h-0 overflow-auto px-4 py-2">
        {rows.length === 0 ? (
          <div className="py-10 text-center font-mono text-xs text-slate-500">No workloads match the current filters.</div>
        ) : (
          <div style={{ height: virt.getTotalSize(), position: "relative" }}>
            {virt.getVirtualItems().map((vi) => {
              const w = rows[vi.index];
              return (
                <div key={w.workloadId} data-index={vi.index} ref={virt.measureElement} style={{ position: "absolute", top: 0, left: 0, right: 0, transform: `translateY(${vi.start}px)` }} className="pb-2">
                  <WorkloadRow w={w} live={live.get(w.workloadId)} open={expanded.has(w.workloadId)} focused={focusedId === w.workloadId} onToggle={() => toggle(w.workloadId)} />
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}

function WorkloadRow({ w, live, open, focused, onToggle }: { w: WorkloadItem; live: LiveUtil | undefined; open: boolean; focused: boolean; onToggle: () => void }) {
  const meta = FAILURE_CATEGORY_META[w.failureCategory] ?? FAILURE_CATEGORY_META.NONE;
  const gpuTotal = totalGpus(w);
  const nodeNames = [...new Set(w.pods.map((p) => p.nodeName).filter((n): n is string => !!n))];
  const runPct = w.totalPods > 0 ? (w.runningPods / w.totalPods) * 100 : 0;
  const blockedPct = w.totalPods > 0 ? ((w.pendingPods + w.unschedulablePods) / w.totalPods) * 100 : 0;
  const avgCompute = live && live.lines ? live.compute / live.lines : null;
  const avgVram = live && live.lines ? live.vram / live.lines : null;
  const disclosure = w.schedulingDetails ? "workload details" : "pods";
  const messageInDetails = open && w.schedulerMessage
    && w.schedulingDetails?.conditions.some((condition) => condition.message === w.schedulerMessage);

  return (
    <div data-testid={`workload-row-${w.workloadId}`} className={`rounded-lg border bg-panel-900/95 p-3 font-mono text-xs space-y-2 ${focused ? "border-violet-400 ring-1 ring-violet-400/50" : "border-slate-800"}`}>
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" onClick={onToggle} aria-expanded={open} aria-label={`${open ? "Collapse" : "Expand"} ${disclosure}`} className="text-slate-400 hover:text-white">
          {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
        </button>
        <span className="font-bold text-slate-100">{w.workloadId}</span>
        <span className={`rounded border px-1.5 py-0.5 text-[10px] ${PHASE_BADGE[w.phase]}`}>{w.phase}</span>
        <span className="rounded border border-slate-700 bg-slate-800/70 px-1.5 py-0.5 text-[10px] text-slate-300">{w.workloadType}</span>
        <span className="rounded border border-slate-700 bg-slate-800/70 px-1.5 py-0.5 text-[10px] text-slate-300">{w.priorityClass}</span>
        <span className="text-[10px] text-slate-500">{w.utilProfile}</span>
        <WorkloadSchedulingBadges workload={w} />
        {w.isGang && <span className="rounded border border-violet-500/40 bg-violet-500/10 px-1.5 py-0.5 text-[10px] text-violet-200">gang{w.gangId ? ` ${w.gangId}` : ""}</span>}
        <div className="ml-auto flex items-center gap-1.5">
          <button type="button" onClick={() => { void clusterStore.selectWorkloadForXRay(w.workloadId); clusterStore.setActiveView("nodes"); }} className="inline-flex items-center gap-1 rounded border border-violet-500/40 bg-violet-500/10 px-2 py-1 text-[10px] text-violet-200 hover:bg-violet-500/20">
            <Crosshair className="h-3 w-3" /> X-Ray Nodes
          </button>
          <button type="button" onClick={() => clusterStore.openYaml({ kind: "workload", name: w.workloadId })} className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-[10px] text-amber-200 hover:bg-amber-500/20">
            <FileCode2 className="h-3 w-3" /> {"{ }"} YAML
          </button>
          <EvictWorkloadButton workload={w} />
        </div>
      </div>

      <div>
        <div className="flex h-2 overflow-hidden rounded bg-slate-900 border border-slate-800">
          <div className="bg-emerald-500" style={{ width: `${runPct}%` }} />
          <div className={w.phase === "Unschedulable" ? "bg-rose-500" : "bg-cyan-500"} style={{ width: `${blockedPct}%` }} />
        </div>
        <div className="mt-1 text-[11px] text-slate-300">{replicaText(w)}</div>
      </div>

      <div className="flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-400">
        <span>
          {w.perPodGpuRequest > 0 ? `${w.perPodGpuRequest}× ${shortSkuLabel(w.targetGpuSku ?? w.gpuResourceName)} per pod · ${gpuTotal} total` : "CPU only"}
        </span>
        <span>{w.perPodCpuCores}c · {formatGiB(w.perPodRamMiB)} per pod</span>
        {w.nvlinkContiguous && <span className="text-amber-300">NVLink-contiguous</span>}
        {w.requiredRackTopology && <span className="text-amber-300">single rack</span>}
        {w.requiredSpine && <span className="text-amber-300">{w.requiredSpine}</span>}
        {avgCompute !== null && avgVram !== null && (
          <span className={avgCompute < 15 ? "text-rose-300" : "text-emerald-300"}>
            live GPU {avgCompute.toFixed(0)}% compute · {avgVram.toFixed(0)}% VRAM
          </span>
        )}
      </div>

      {w.phase === "Running" ? (
        <div className="flex flex-wrap items-center gap-1">
          {nodeNames.slice(0, 4).map((n) => (
            <button key={n} type="button" onClick={() => clusterStore.inspectNode(n)} className="rounded border border-slate-700 bg-slate-800/70 px-1.5 py-0.5 text-[10px] text-cyan-200 hover:bg-slate-700">{n}</button>
          ))}
          {nodeNames.length > 4 && <span className="text-[10px] text-slate-500">+{nodeNames.length - 4} nodes</span>}
        </div>
      ) : (
        <div className="text-[11px]">
          <span className={`mr-2 rounded border px-1.5 py-0.5 text-[10px] ${meta.badgeClass}`}>{meta.shortLabel}</span>
          {!messageInDetails && <span className="text-slate-400">{w.schedulerMessage ?? "Waiting for scheduler"}</span>}
        </div>
      )}

      {open && <WorkloadSchedulingDetails workload={w} />}
      {open && w.pods.length > 0 && (
        <table className="w-full border-t border-slate-800 text-[11px]">
          <thead>
            <tr className="text-left text-[10px] uppercase text-slate-500">
              <th className="py-1 font-normal">Pod</th>
              <th className="font-normal">Phase</th>
              <th className="font-normal">Node</th>
              <th className="font-normal">Message</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {w.pods.map((p) => (
              <tr key={p.name} className="border-t border-slate-800/60 align-top">
                <td className="py-1 pr-2 text-slate-200">{p.name}</td>
                <td className="pr-2"><span className={`rounded border px-1 text-[10px] ${PHASE_BADGE[p.phase]}`}>{p.phase}</span></td>
                <td className="pr-2">
                  {p.nodeName ? (
                    <button type="button" onClick={() => clusterStore.inspectNode(p.nodeName)} className="text-cyan-300 hover:underline">{p.nodeName}</button>
                  ) : (
                    <span className="text-slate-500">Unassigned</span>
                  )}
                </td>
                <td className="pr-2 text-slate-400">{p.schedulerMessage ?? ""}</td>
                <td className="text-right">
                  <button type="button" onClick={() => clusterStore.openYaml({ kind: "pod", name: p.name })} className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 text-[10px] text-amber-200 hover:bg-amber-500/20">{"{ }"} YAML</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
