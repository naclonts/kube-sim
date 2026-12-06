import { useVirtualizer } from "@tanstack/react-virtual";
import { FlaskConical, Loader2, ServerOff } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { clusterStore, useClusterStore } from "../store/clusterStore";
import { NODE_FIT_META } from "../utils/format";
import { AddNodeForm } from "./AddNodeForm";
import { NodeCard } from "./NodeCard";
import { NodeFilterBar } from "./NodeFilterBar";

export function NodeGrid() {
  const nodes = useClusterStore((s) => s.nodes);
  const snapshotVersion = useClusterStore((s) => s.snapshotVersion);
  // Subscribe to tickVersion so visible virtualized cards re-render smoothly at 1 Hz
  useClusterStore((s) => s.tickVersion);

  const filters = useClusterStore((s) => s.filters);
  const diagnosisByNode = useClusterStore((s) => s.diagnosisByNode);
  const inspectedNodeName = useClusterStore((s) => s.inspectedNodeName);
  const scrollTargetNodeName = useClusterStore((s) => s.scrollTargetNodeName);
  const scrollRequestSeq = useClusterStore((s) => s.scrollRequestSeq);
  const connectionState = useClusterStore((s) => s.connectionState);
  const seedingInProgress = useClusterStore((s) => s.seedingInProgress);

  const scrollParentRef = useRef<HTMLDivElement | null>(null);
  const [columns, setColumns] = useState<number>(3);

  // Responsive multi-column calculation via ResizeObserver
  useEffect(() => {
    const el = scrollParentRef.current;
    if (!el) return;
    const updateCols = () => {
      const w = el.clientWidth;
      if (w >= 1340) setColumns(4);
      else if (w >= 960) setColumns(3);
      else if (w >= 620) setColumns(2);
      else setColumns(1);
    };
    updateCols();
    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(updateCols);
      ro.observe(el);
      return () => ro.disconnect();
    }
  }, []);

  // Compute quick filter badge counts across all nodes
  const counts = useMemo(() => {
    let fragmented = 0;
    let stranded = 0;
    let idleHoarded = 0;
    let freeGpu = 0;
    for (let i = 0; i < nodes.length; i++) {
      const n = nodes[i];
      if (n.isFragmented) fragmented++;
      if (n.isStrandedByCpuOrRam) stranded++;
      if (n.isIdleHoarded) idleHoarded++;
      if (n.freeGpuEquivalents >= 0.25) freeGpu++;
    }
    return { fragmented, stranded, idleHoarded, freeGpu };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nodes, snapshotVersion]);

  // Filter & sort node list
  const filteredNodes = useMemo(() => {
    const q = filters.search.trim().toLowerCase();
    const out = nodes.filter((n) => {
      if (filters.spine && n.spine !== filters.spine) return false;
      if (filters.rack && n.rack !== filters.rack) return false;
      if (filters.sku !== "all" && n.gpuProduct !== filters.sku) return false;
      if (filters.mode !== "all" && n.gpuMode !== filters.mode) return false;

      if (filters.xrayCode) {
        const ev = diagnosisByNode.get(n.name);
        if (!ev || ev.code !== filters.xrayCode) return false;
      }

      switch (filters.quickFilter) {
        case "fragmented":
          if (!n.isFragmented) return false;
          break;
        case "stranded":
          if (!n.isStrandedByCpuOrRam) return false;
          break;
        case "idle-hoarded":
          if (!n.isIdleHoarded) return false;
          break;
        case "free-gpu":
          if (n.freeGpuEquivalents < 0.25) return false;
          break;
        case "xray-fit": {
          const ev = diagnosisByNode.get(n.name);
          if (!ev || !ev.fit) return false;
          break;
        }
        case "xray-nearmiss": {
          const ev = diagnosisByNode.get(n.name);
          if (!ev || !NODE_FIT_META[ev.code]?.isNearMiss) return false;
          break;
        }
        default:
          break;
      }

      if (q) {
        const matchesMeta =
          n.name.toLowerCase().includes(q) ||
          n.rack.toLowerCase().includes(q) ||
          n.spine.toLowerCase().includes(q) ||
          n.nodePool.toLowerCase().includes(q) ||
          n.gpuProduct.toLowerCase().includes(q);
        if (matchesMeta) return true;

        for (let g = 0; g < n.gpuLines.length; g++) {
          const gl = n.gpuLines[g];
          if (
            (gl.workloadId && gl.workloadId.toLowerCase().includes(q)) ||
            (gl.podName && gl.podName.toLowerCase().includes(q))
          ) {
            return true;
          }
        }
        return false;
      }

      return true;
    });

    if (filters.sortBy !== "topology") {
      out.sort((a, b) => {
        switch (filters.sortBy) {
          case "gpu-util-desc":
            return b.avgGpuComputeUtilPct - a.avgGpuComputeUtilPct;
          case "idle-waste-desc": {
            const wasteA =
              a.totalGpuEquivalents > 0
                ? (a.allocatedGpuEquivalents / a.totalGpuEquivalents) * 100 -
                  a.avgGpuComputeUtilPct
                : -100;
            const wasteB =
              b.totalGpuEquivalents > 0
                ? (b.allocatedGpuEquivalents / b.totalGpuEquivalents) * 100 -
                  b.avgGpuComputeUtilPct
                : -100;
            return wasteB - wasteA;
          }
          case "free-gpu-desc":
            return b.freeGpuEquivalents - a.freeGpuEquivalents;
          case "cpu-util-desc":
            return b.cpuUtilPct - a.cpuUtilPct;
          default:
            return 0;
        }
      });
    }

    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nodes, snapshotVersion, filters, diagnosisByNode]);

  const rowCount = Math.ceil(filteredNodes.length / columns);

  const rowVirtualizer = useVirtualizer({
    count: rowCount,
    getScrollElement: () => scrollParentRef.current,
    estimateSize: () => 290,
    overscan: 4,
  });

  // Scroll virtualizer directly to target node when clicked from Canvas
  useEffect(() => {
    if (!scrollTargetNodeName || scrollRequestSeq === 0) return;
    const idx = filteredNodes.findIndex((n) => n.name === scrollTargetNodeName);
    if (idx >= 0) {
      const targetRow = Math.floor(idx / columns);
      rowVirtualizer.scrollToIndex(targetRow, { align: "center" });
    } else {
      // If current filters hid the clicked node, clear filters so user jumps straight to it
      clusterStore.resetFilters();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scrollRequestSeq, scrollTargetNodeName]);

  const virtualRows = rowVirtualizer.getVirtualItems();

  return (
    <div className="flex flex-col flex-1 min-h-0 min-w-0 bg-panel-950 bg-grid-subtle">
      <AddNodeForm />
      <NodeFilterBar
        totalNodes={nodes.length}
        filteredCount={filteredNodes.length}
        counts={counts}
      />

      <div
        ref={scrollParentRef}
        className="flex-1 overflow-y-auto px-3.5 py-3 min-h-0"
      >
        {nodes.length === 0 ? (
          <div className="h-full flex flex-col items-center justify-center text-center p-8">
            {connectionState === "connecting" || seedingInProgress ? (
              <div className="max-w-md space-y-3">
                <Loader2 className="h-8 w-8 animate-spin text-cyan-400 mx-auto" />
                <div className="font-mono text-sm font-semibold text-slate-200">
                  {seedingInProgress
                    ? "Seeding Simulated KWOK Fleet..."
                    : "Connecting to kube-sim Backend (:8765)..."}
                </div>
                <p className="text-xs text-slate-400">
                  Synchronizing live Kubernetes Nodes, GPU/MIG slot topology, and
                  1 Hz telemetry stream.
                </p>
              </div>
            ) : (
              <div className="max-w-md rounded-xl border border-slate-800 bg-panel-900/90 p-6 space-y-3 shadow-lg">
                <ServerOff className={`h-9 w-9 mx-auto ${connectionState === "backend-unreachable" ? "text-rose-400" : "text-cyan-400"}`} />
                <div className="font-mono text-sm font-bold text-slate-100">
                  {connectionState === "backend-unreachable"
                    ? "Live Backend (:8765) Unreachable"
                    : "No nodes in this scenario"}
                </div>
                <p className="text-xs text-slate-400 leading-relaxed">
                  {connectionState === "backend-unreachable"
                    ? "Start the backend bridge on 127.0.0.1:8765 (default live mode), or launch the built-in client-side Offline Simulator Preview to inspect 500–5,000 node topologies immediately."
                    : "Enter a name and choose a type above to add your first node, or apply a scenario preset."}
                </p>
                {connectionState === "backend-unreachable" && (
                  <div className="pt-1 flex items-center justify-center gap-2">
                    <button
                      type="button"
                      onClick={() => clusterStore.retryLiveConnection()}
                      className="rounded-md border border-slate-700 bg-slate-800 hover:bg-slate-700 px-3 py-1.5 font-mono text-xs text-slate-200 transition"
                    >
                      Retry Live Backend
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        clusterStore.setOfflinePreview(true, "default-500")
                      }
                      className="inline-flex items-center gap-1.5 rounded-md border border-amber-400/50 bg-amber-500/20 hover:bg-amber-500/30 px-3 py-1.5 font-mono text-xs font-semibold text-amber-200 transition"
                    >
                      <FlaskConical className="h-3.5 w-3.5" />
                      Launch Offline Preview
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        ) : filteredNodes.length === 0 ? (
          <div className="h-48 flex flex-col items-center justify-center text-center gap-2">
            <div className="font-mono text-xs text-slate-400">
              No nodes match the active filter criteria.
            </div>
            <button
              type="button"
              onClick={() => clusterStore.resetFilters()}
              className="rounded border border-cyan-500/40 bg-cyan-500/15 px-3 py-1 font-mono text-xs text-cyan-200 hover:bg-cyan-500/25 transition"
            >
              Reset Node Filters
            </button>
          </div>
        ) : (
          <div
            style={{
              height: `${rowVirtualizer.getTotalSize()}px`,
              width: "100%",
              position: "relative",
            }}
          >
            {virtualRows.map((virtualRow) => {
              const startIdx = virtualRow.index * columns;
              const rowSlice = filteredNodes.slice(startIdx, startIdx + columns);

              return (
                <div
                  key={virtualRow.key}
                  data-index={virtualRow.index}
                  ref={rowVirtualizer.measureElement}
                  style={{
                    position: "absolute",
                    top: 0,
                    left: 0,
                    width: "100%",
                    transform: `translateY(${virtualRow.start}px)`,
                  }}
                  className="pb-3"
                >
                  <div
                    className="grid gap-3"
                    style={{
                      gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
                    }}
                  >
                    {rowSlice.map((node) => (
                      <NodeCard
                        key={node.name}
                        node={node}
                        isInspected={inspectedNodeName === node.name}
                        xrayEvaluation={diagnosisByNode.get(node.name)}
                        onSelect={(name) => clusterStore.inspectNode(name, false)}
                      />
                    ))}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}
