import {
  ChevronDown,
  ChevronUp,
  Crosshair,
  Maximize2,
  Minimize2,
  Network,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { clusterStore, useClusterStore } from "../store/clusterStore";
import type {
  CanvasColorMode,
  NodeFitEvaluation,
  NodeSnapshot,
} from "../types/cluster";
import {
  formatGiB,
  formatPct,
  NODE_FIT_META,
  shortSkuLabel,
} from "../utils/format";

interface CellHitBox {
  x: number;
  y: number;
  w: number;
  h: number;
  nodeIndex: number;
}

interface RackHitBox {
  x: number;
  y: number;
  w: number;
  h: number;
  spine: string;
  rack: string;
  nodeCount: number;
}

interface SpineHitBox {
  x: number;
  y: number;
  w: number;
  h: number;
  spine: string;
  nodeCount: number;
}

function getNodeCellColor(
  node: NodeSnapshot,
  mode: CanvasColorMode,
  xrayEval: NodeFitEvaluation | undefined
): string {
  if (mode === "xray") {
    if (!xrayEval) return "#1e293b";
    return NODE_FIT_META[xrayEval.code]?.hex ?? "#334155";
  }

  if (mode === "sku") {
    switch (node.gpuProduct) {
      case "NVIDIA-H100-80GB":
        return "#d946ef"; // fuchsia-500
      case "NVIDIA-A100-80GB":
        return node.gpuMode === "mig" ? "#14b8a6" : "#06b6d4"; // teal vs cyan
      case "NVIDIA-L40S-48GB":
        return "#38bdf8"; // sky-400
      case "NVIDIA-L4-24GB":
        return "#818cf8"; // indigo-400
      default:
        return "#475569"; // slate-600 CPU
    }
  }

  if (mode === "stranding-frag") {
    if (node.gpuMode === "none" || node.totalGpuEquivalents <= 0) {
      return "#1e293b";
    }
    if (node.isStrandedByCpuOrRam) {
      return "#f43f5e"; // vivid rose: CPU/RAM stranded GPUs
    }
    if (node.isFragmented) {
      return "#f59e0b"; // amber: fragmented free GPU slots
    }
    if (node.freeGpuEquivalents >= node.totalGpuEquivalents * 0.95) {
      return "#22d3ee"; // completely free GPU host
    }
    return "#10b981"; // cleanly packed GPU host
  }

  if (mode === "waste") {
    if (node.gpuMode === "none" || node.totalGpuEquivalents <= 0) {
      return "#1e293b";
    }
    const allocPct =
      (node.allocatedGpuEquivalents / Math.max(1, node.totalGpuEquivalents)) * 100;
    const wasteGap = allocPct - node.avgGpuComputeUtilPct;
    if (node.isIdleHoarded || wasteGap >= 45) {
      return "#f43f5e"; // severe idle hoarding
    }
    if (wasteGap >= 25) {
      return "#fb923c"; // moderate over-reservation
    }
    if (allocPct < 10) {
      return "#334155"; // unallocated
    }
    return "#10b981"; // productive allocation
  }

  // Default: "util-vs-alloc" (Active GPU/CPU Compute Utilization)
  if (node.gpuMode === "none" || node.totalGpuEquivalents <= 0) {
    return node.cpuUtilPct > 75 ? "#64748b" : "#334155";
  }
  if (node.allocatedGpuEquivalents <= 0.01) {
    return "#1e293b"; // unallocated GPU host
  }
  const u = node.avgGpuComputeUtilPct;
  if (u < 15) return "#f43f5e"; // allocated but <15% compute (hoarded!)
  if (u < 40) return "#f59e0b"; // low/cpu-bottlenecked
  if (u < 70) return "#06b6d4"; // medium-high active
  return "#10b981"; // 70..100% saturated compute
}

const COLOR_MODE_OPTIONS: { id: CanvasColorMode; label: string }[] = [
  { id: "util-vs-alloc", label: "GPU Utilization" },
  { id: "waste", label: "Alloc vs Idle Waste" },
  { id: "stranding-frag", label: "Stranded & Frag" },
  { id: "sku", label: "GPU SKU" },
  { id: "xray", label: "X-Ray Diagnosis" },
];

export function TopologyCanvas() {
  const nodes = useClusterStore((s) => s.nodes);
  const snapshotVersion = useClusterStore((s) => s.snapshotVersion);
  const tickVersion = useClusterStore((s) => s.tickVersion);
  const colorMode = useClusterStore((s) => s.canvasColorMode);
  const diagnosisByNode = useClusterStore((s) => s.diagnosisByNode);
  const selectedWorkloadId = useClusterStore((s) => s.selectedWorkloadId);
  const inspectedNodeName = useClusterStore((s) => s.inspectedNodeName);
  const activeSpineFilter = useClusterStore((s) => s.filters.spine);
  const activeRackFilter = useClusterStore((s) => s.filters.rack);

  const [sizeMode, setSizeMode] = useState<"compact" | "expanded" | "collapsed">(
    "compact"
  );
  const [canvasSize, setCanvasSize] = useState<{ width: number; height: number }>({
    width: 960,
    height: 184,
  });

  const [hovered, setHovered] = useState<{
    x: number;
    y: number;
    nodeIdx: number | null;
    spine: string | null;
    rack: string | null;
    rackCount?: number;
  } | null>(null);

  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  const cellHitsRef = useRef<CellHitBox[]>([]);
  const rackHitsRef = useRef<RackHitBox[]>([]);
  const spineHitsRef = useRef<SpineHitBox[]>([]);

  const targetHeight =
    sizeMode === "collapsed" ? 0 : sizeMode === "expanded" ? 310 : 186;

  // Observe width changes smoothly
  useEffect(() => {
    const el = containerRef.current;
    if (!el || sizeMode === "collapsed") return;
    const update = () => {
      const rect = el.getBoundingClientRect();
      if (rect.width > 0) {
        setCanvasSize({ width: Math.floor(rect.width), height: targetHeight });
      }
    };
    update();
    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(update);
      ro.observe(el);
      return () => ro.disconnect();
    }
  }, [sizeMode, targetHeight]);

  // Group nodes hierarchically into Spines -> Racks -> nodeIndices only when structural snapshot changes
  const hierarchy = useMemo(() => {
    const spineMap = new Map<string, Map<string, number[]>>();
    for (let i = 0; i < nodes.length; i++) {
      const n = nodes[i];
      let racks = spineMap.get(n.spine);
      if (!racks) {
        racks = new Map();
        spineMap.set(n.spine, racks);
      }
      let list = racks.get(n.rack);
      if (!list) {
        list = [];
        racks.set(n.rack, list);
      }
      list.push(i);
    }
    return Array.from(spineMap.entries()).map(([spine, rackMap]) => ({
      spine,
      racks: Array.from(rackMap.entries()).map(([rack, indices]) => ({
        rack,
        indices,
      })),
    }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nodes, snapshotVersion]);

  // Precompute spatial layout boxes whenever hierarchy or canvas dimensions change
  useEffect(() => {
    if (sizeMode === "collapsed" || hierarchy.length === 0 || canvasSize.width <= 0) {
      cellHitsRef.current = [];
      rackHitsRef.current = [];
      spineHitsRef.current = [];
      return;
    }

    const W = canvasSize.width;
    const H = canvasSize.height;
    const padX = 10;
    const padY = 8;
    const spineGap = hierarchy.length > 6 ? 6 : 8;
    const spineCount = hierarchy.length;

    const spineW = Math.max(
      60,
      (W - padX * 2 - spineGap * (spineCount - 1)) / spineCount
    );
    const spineH = H - padY * 2;

    const nextCells: CellHitBox[] = [];
    const nextRacks: RackHitBox[] = [];
    const nextSpines: SpineHitBox[] = [];

    for (let sIdx = 0; sIdx < spineCount; sIdx++) {
      const spineGroup = hierarchy[sIdx];
      const sx = padX + sIdx * (spineW + spineGap);
      const sy = padY;

      const spineTotalNodes = spineGroup.racks.reduce(
        (acc, r) => acc + r.indices.length,
        0
      );
      nextSpines.push({
        x: sx,
        y: sy,
        w: spineW,
        h: 18,
        spine: spineGroup.spine,
        nodeCount: spineTotalNodes,
      });

      const innerX = sx + 5;
      const innerY = sy + 21;
      const innerW = Math.max(20, spineW - 10);
      const innerH = Math.max(24, spineH - 25);

      const rackCount = spineGroup.racks.length;
      // Arrange racks in a clean sub-grid inside each spine column
      const rackCols =
        rackCount >= 12 ? 3 : rackCount >= 6 ? 2 : 1;
      const rackRows = Math.max(1, Math.ceil(rackCount / rackCols));
      const rGap = rackCount >= 10 ? 3 : 4;

      const rackW = Math.max(12, (innerW - rGap * (rackCols - 1)) / rackCols);
      const rackH = Math.max(10, (innerH - rGap * (rackRows - 1)) / rackRows);

      for (let rIdx = 0; rIdx < rackCount; rIdx++) {
        const rackGroup = spineGroup.racks[rIdx];
        const rCol = rIdx % rackCols;
        const rRow = Math.floor(rIdx / rackCols);
        const rx = innerX + rCol * (rackW + rGap);
        const ry = innerY + rRow * (rackH + rGap);

        nextRacks.push({
          x: rx,
          y: ry,
          w: rackW,
          h: rackH,
          spine: spineGroup.spine,
          rack: rackGroup.rack,
          nodeCount: rackGroup.indices.length,
        });

        const showRackLabel = rackH >= 26 && rackW >= 42;
        const padInside = rackH >= 18 ? 2.5 : 1.5;
        const topOffset = showRackLabel ? 11 : padInside;

        const cAreaX = rx + padInside;
        const cAreaY = ry + topOffset;
        const cAreaW = Math.max(4, rackW - padInside * 2);
        const cAreaH = Math.max(4, rackH - topOffset - padInside);

        const nCount = rackGroup.indices.length;
        if (nCount === 0) continue;

        const aspect = cAreaW / Math.max(1, cAreaH);
        const nCols = Math.max(1, Math.ceil(Math.sqrt(nCount * aspect)));
        const nRows = Math.max(1, Math.ceil(nCount / nCols));
        const cellGap = cAreaW / nCols >= 6 && cAreaH / nRows >= 6 ? 1.2 : 0.6;

        const cellW = Math.max(1.5, (cAreaW - cellGap * (nCols - 1)) / nCols);
        const cellH = Math.max(1.5, (cAreaH - cellGap * (nRows - 1)) / nRows);

        for (let k = 0; k < nCount; k++) {
          const col = k % nCols;
          const row = Math.floor(k / nCols);
          nextCells.push({
            x: cAreaX + col * (cellW + cellGap),
            y: cAreaY + row * (cellH + cellGap),
            w: cellW,
            h: cellH,
            nodeIndex: rackGroup.indices[k],
          });
        }
      }
    }

    cellHitsRef.current = nextCells;
    rackHitsRef.current = nextRacks;
    spineHitsRef.current = nextSpines;
  }, [hierarchy, canvasSize, sizeMode]);

  // 60fps requestAnimationFrame Canvas Draw pass on tick/color/filter/selection change
  useEffect(() => {
    if (sizeMode === "collapsed") return;
    const canvas = canvasRef.current;
    if (!canvas || canvasSize.width <= 0 || canvasSize.height <= 0) return;

    const rafId = window.requestAnimationFrame(() => {
      const dpr = window.devicePixelRatio || 1;
      const targetW = Math.floor(canvasSize.width * dpr);
      const targetH = Math.floor(canvasSize.height * dpr);
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }

      const ctx = canvas.getContext("2d");
      if (!ctx) return;

      ctx.save();
      ctx.scale(dpr, dpr);

      // Clear background
      ctx.fillStyle = "#060911";
      ctx.fillRect(0, 0, canvasSize.width, canvasSize.height);

      const spines = spineHitsRef.current;
      const racks = rackHitsRef.current;
      const cells = cellHitsRef.current;

      // Draw Spine containers
      for (let i = 0; i < spines.length; i++) {
        const sp = spines[i];
        const isSpineSelected = activeSpineFilter === sp.spine;
        const fullSpineH = canvasSize.height - 16;

        ctx.fillStyle = isSpineSelected
          ? "rgba(6, 182, 212, 0.08)"
          : "rgba(15, 23, 42, 0.55)";
        ctx.strokeStyle = isSpineSelected
          ? "rgba(34, 211, 238, 0.7)"
          : "rgba(30, 41, 59, 0.9)";
        ctx.lineWidth = isSpineSelected ? 1.5 : 1;

        ctx.beginPath();
        ctx.roundRect(sp.x, sp.y, sp.w, fullSpineH, 5);
        ctx.fill();
        ctx.stroke();

        // Spine header label
        ctx.fillStyle = isSpineSelected ? "#67e8f9" : "#94a3b8";
        ctx.font = "600 10px 'JetBrains Mono', monospace";
        const shortSpine = sp.spine.replace("spine-", "S");
        const label =
          sp.w >= 115 ? `${sp.spine.toUpperCase()} (${sp.nodeCount})` : `${shortSpine}·${sp.nodeCount}`;
        ctx.fillText(label, sp.x + 6, sp.y + 13);
      }

      // Draw Rack sub-tiles
      for (let i = 0; i < racks.length; i++) {
        const rk = racks[i];
        const isRackSelected = activeRackFilter === rk.rack;
        ctx.fillStyle = isRackSelected
          ? "rgba(14, 165, 233, 0.14)"
          : "rgba(9, 13, 22, 0.85)";
        ctx.strokeStyle = isRackSelected
          ? "rgba(56, 189, 248, 0.85)"
          : "rgba(30, 41, 59, 0.7)";
        ctx.lineWidth = 1;

        ctx.beginPath();
        ctx.roundRect(rk.x, rk.y, rk.w, rk.h, 3);
        ctx.fill();
        ctx.stroke();

        if (rk.h >= 26 && rk.w >= 42) {
          ctx.fillStyle = isRackSelected ? "#7dd3fc" : "#64748b";
          ctx.font = "500 8.5px 'JetBrains Mono', monospace";
          const shortRack = rk.rack.split("-").pop() ?? rk.rack;
          ctx.fillText(shortRack, rk.x + 3, rk.y + 9);
        }
      }

      // Draw all 500–5,000 Node cells
      let selectedBox: CellHitBox | null = null;
      for (let i = 0; i < cells.length; i++) {
        const cell = cells[i];
        const node = nodes[cell.nodeIndex];
        if (!node) continue;

        const xrayEval =
          colorMode === "xray" ? diagnosisByNode.get(node.name) : undefined;
        ctx.fillStyle = getNodeCellColor(node, colorMode, xrayEval);

        // Dim filtered-out spines/racks subtly when a topology filter is active
        const dimmed =
          (activeSpineFilter && node.spine !== activeSpineFilter) ||
          (activeRackFilter && node.rack !== activeRackFilter);

        if (dimmed) {
          ctx.globalAlpha = 0.24;
        }
        ctx.fillRect(cell.x, cell.y, cell.w, cell.h);
        if (dimmed) {
          ctx.globalAlpha = 1.0;
        }

        if (inspectedNodeName && node.name === inspectedNodeName) {
          selectedBox = cell;
        }
      }

      // Highlight inspected node
      if (selectedBox) {
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 1.75;
        ctx.strokeRect(
          selectedBox.x - 1,
          selectedBox.y - 1,
          selectedBox.w + 2,
          selectedBox.h + 2
        );
      }

      ctx.restore();
    });

    return () => window.cancelAnimationFrame(rafId);
  }, [
    nodes,
    tickVersion,
    snapshotVersion,
    canvasSize,
    sizeMode,
    colorMode,
    diagnosisByNode,
    inspectedNodeName,
    activeSpineFilter,
    activeRackFilter,
  ]);

  const handleMouseMove = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;

    // 1. Check Node Cells
    const cells = cellHitsRef.current;
    for (let i = 0; i < cells.length; i++) {
      const c = cells[i];
      if (mx >= c.x && mx <= c.x + c.w && my >= c.y && my <= c.y + c.h) {
        const n = nodes[c.nodeIndex];
        setHovered({
          x: mx,
          y: my,
          nodeIdx: c.nodeIndex,
          spine: n?.spine ?? null,
          rack: n?.rack ?? null,
        });
        return;
      }
    }

    // 2. Check Spine Header
    const spines = spineHitsRef.current;
    for (let i = 0; i < spines.length; i++) {
      const s = spines[i];
      if (mx >= s.x && mx <= s.x + s.w && my >= s.y && my <= s.y + s.h) {
        setHovered({
          x: mx,
          y: my,
          nodeIdx: null,
          spine: s.spine,
          rack: null,
          rackCount: s.nodeCount,
        });
        return;
      }
    }

    // 3. Check Rack Container
    const racks = rackHitsRef.current;
    for (let i = 0; i < racks.length; i++) {
      const r = racks[i];
      if (mx >= r.x && mx <= r.x + r.w && my >= r.y && my <= r.y + r.h) {
        setHovered({
          x: mx,
          y: my,
          nodeIdx: null,
          spine: r.spine,
          rack: r.rack,
          rackCount: r.nodeCount,
        });
        return;
      }
    }

    setHovered(null);
  };

  const handleClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    const mx = e.clientX - rect.left;
    const my = e.clientY - rect.top;

    const cells = cellHitsRef.current;
    for (let i = 0; i < cells.length; i++) {
      const c = cells[i];
      if (mx >= c.x && mx <= c.x + c.w && my >= c.y && my <= c.y + c.h) {
        const node = nodes[c.nodeIndex];
        if (node) {
          clusterStore.inspectNode(node.name, true);
        }
        return;
      }
    }

    const spines = spineHitsRef.current;
    for (let i = 0; i < spines.length; i++) {
      const s = spines[i];
      if (mx >= s.x && mx <= s.x + s.w && my >= s.y && my <= s.y + s.h) {
        clusterStore.focusSpineOrRack(
          activeSpineFilter === s.spine ? null : s.spine,
          null
        );
        return;
      }
    }

    const racks = rackHitsRef.current;
    for (let i = 0; i < racks.length; i++) {
      const r = racks[i];
      if (mx >= r.x && mx <= r.x + r.w && my >= r.y && my <= r.y + r.h) {
        clusterStore.focusSpineOrRack(
          r.spine,
          activeRackFilter === r.rack ? null : r.rack
        );
        return;
      }
    }
  };

  const hoveredNode =
    hovered && hovered.nodeIdx !== null ? nodes[hovered.nodeIdx] : null;
  const hoveredXray = hoveredNode
    ? diagnosisByNode.get(hoveredNode.name)
    : undefined;

  return (
    <section
      aria-label="Spine and Rack Topology Map"
      className="shrink-0 border-b border-slate-800/90 bg-panel-900/80"
    >
      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-1.5 border-b border-slate-800/60">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() =>
              setSizeMode((m) => (m === "collapsed" ? "compact" : "collapsed"))
            }
            className="inline-flex items-center gap-1.5 font-mono text-xs font-semibold text-slate-200 hover:text-cyan-300 transition"
          >
            <Network className="h-3.5 w-3.5 text-cyan-400" />
            <span>Spine → Rack Topology Canvas</span>
            <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-400">
              {hierarchy.length} Spines · {nodes.length.toLocaleString()} Nodes
            </span>
            {sizeMode === "collapsed" ? (
              <ChevronDown className="h-3.5 w-3.5 text-slate-400" />
            ) : (
              <ChevronUp className="h-3.5 w-3.5 text-slate-400" />
            )}
          </button>

          {(activeSpineFilter || activeRackFilter) && (
            <div className="flex items-center gap-1 rounded bg-cyan-500/15 border border-cyan-400/40 px-2 py-0.5 text-[10px] font-mono text-cyan-200">
              <span>
                Focused: {activeRackFilter ?? activeSpineFilter}
              </span>
              <button
                type="button"
                onClick={() => clusterStore.focusSpineOrRack(null, null)}
                className="hover:text-white"
                title="Clear topology focus"
              >
                <X className="h-3 w-3" />
              </button>
            </div>
          )}
        </div>

        {/* Color Mode Selector + Legend + Resize */}
        <div className="flex flex-wrap items-center gap-2">
          {/* Micro Legend for active color mode */}
          <div className="hidden lg:flex items-center gap-2.5 text-[10px] font-mono text-slate-400 mr-1">
            {colorMode === "util-vs-alloc" && (
              <>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-emerald-500" />
                  &gt;70% Util
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-cyan-500" />
                  40–70%
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-amber-500" />
                  15–40%
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-rose-500" />
                  &lt;15% Hoarded
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-slate-800 border border-slate-600" />
                  Free
                </span>
              </>
            )}
            {colorMode === "stranding-frag" && (
              <>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-rose-500" />
                  CPU/RAM Stranded
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-amber-500" />
                  Fragmented GPUs
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-cyan-400" />
                  Empty Host
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-emerald-500" />
                  Packed
                </span>
              </>
            )}
            {colorMode === "waste" && (
              <>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-rose-500" />
                  Idle Hoarded
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-orange-400" />
                  Over-Reserved
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-emerald-500" />
                  Efficient
                </span>
              </>
            )}
            {colorMode === "sku" && (
              <>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-fuchsia-500" />
                  H100
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-cyan-500" />
                  A100
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-teal-500" />
                  A100-MIG
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-sky-400" />
                  L40S
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-indigo-400" />
                  L4
                </span>
              </>
            )}
            {colorMode === "xray" && (
              <>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-emerald-500" />
                  Fit
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-amber-500" />
                  Frag GPU
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-violet-500" />
                  NVLink Split
                </span>
                <span className="flex items-center gap-1">
                  <i className="inline-block h-2 w-2 rounded-xs bg-rose-500" />
                  CPU/RAM Stranded
                </span>
              </>
            )}
          </div>

          <div className="flex items-center rounded-md border border-slate-800 bg-panel-950 p-0.5">
            {COLOR_MODE_OPTIONS.map((opt) => {
              if (opt.id === "xray" && !selectedWorkloadId && colorMode !== "xray") {
                return null;
              }
              const active = colorMode === opt.id;
              return (
                <button
                  key={opt.id}
                  type="button"
                  onClick={() => clusterStore.setCanvasColorMode(opt.id)}
                  className={`rounded px-2 py-0.5 font-mono text-[10px] transition flex items-center gap-1 ${
                    active
                      ? opt.id === "xray"
                        ? "bg-violet-500/25 text-violet-200 border border-violet-400/50 font-semibold"
                        : "bg-slate-800 text-cyan-300 border border-slate-700 font-semibold"
                      : "text-slate-400 hover:text-slate-200 border border-transparent"
                  }`}
                >
                  {opt.id === "xray" && <Crosshair className="h-2.5 w-2.5" />}
                  {opt.label}
                </button>
              );
            })}
          </div>

          {sizeMode !== "collapsed" && (
            <button
              type="button"
              onClick={() =>
                setSizeMode((m) => (m === "expanded" ? "compact" : "expanded"))
              }
              className="rounded border border-slate-800 bg-panel-950 p-1 text-slate-400 hover:text-slate-200 transition"
              title={
                sizeMode === "expanded"
                  ? "Compact topology height"
                  : "Expand topology height"
              }
            >
              {sizeMode === "expanded" ? (
                <Minimize2 className="h-3.5 w-3.5" />
              ) : (
                <Maximize2 className="h-3.5 w-3.5" />
              )}
            </button>
          )}
        </div>
      </div>

      {/* Canvas Surface */}
      {sizeMode !== "collapsed" && (
        <div
          ref={containerRef}
          className="relative w-full select-none"
          style={{ height: `${targetHeight}px` }}
        >
          <canvas
            ref={canvasRef}
            onMouseMove={handleMouseMove}
            onMouseLeave={() => setHovered(null)}
            onClick={handleClick}
            className="block w-full h-full cursor-pointer"
          />

          {/* Instant Floating Telemetry Tooltip */}
          {hovered && (
            <div
              className="pointer-events-none absolute z-30 w-64 rounded-lg border border-slate-700/90 bg-slate-950/95 p-2.5 shadow-xl backdrop-blur-xs text-[11px] font-mono"
              style={{
                left: `${Math.min(
                  Math.max(8, hovered.x + 14),
                  Math.max(8, canvasSize.width - 268)
                )}px`,
                top: `${Math.max(6, Math.min(hovered.y - 10, targetHeight - 135))}px`,
              }}
            >
              {hoveredNode ? (
                <div className="space-y-1">
                  <div className="flex items-center justify-between gap-1 border-b border-slate-800 pb-1">
                    <span className="font-bold text-slate-100 truncate">
                      {hoveredNode.name}
                    </span>
                    <span className="text-[10px] text-cyan-300 shrink-0">
                      {shortSkuLabel(hoveredNode.gpuProduct)}
                    </span>
                  </div>
                  <div className="text-[10px] text-slate-400 flex justify-between">
                    <span>
                      {hoveredNode.spine} / {hoveredNode.rack}
                    </span>
                    <span>mode: {hoveredNode.gpuMode}</span>
                  </div>
                  {hoveredNode.totalGpuEquivalents > 0 && (
                    <div className="flex justify-between text-slate-200">
                      <span>
                        GPU Alloc: {hoveredNode.allocatedGpuEquivalents}/
                        {hoveredNode.totalGpuEquivalents}
                      </span>
                      <span className="text-emerald-300">
                        Util: {formatPct(hoveredNode.avgGpuComputeUtilPct, 0)}
                      </span>
                    </div>
                  )}
                  <div className="flex justify-between text-[10px] text-slate-300">
                    <span>
                      CPU: {hoveredNode.cpuAllocatedCores}/
                      {hoveredNode.cpuCapacityCores}c (
                      {formatPct(hoveredNode.cpuUtilPct, 0)})
                    </span>
                    <span>
                      RAM: {formatGiB(hoveredNode.ramAllocatedMiB)}/
                      {formatGiB(hoveredNode.ramCapacityMiB)}
                    </span>
                  </div>
                  {(hoveredNode.isStrandedByCpuOrRam ||
                    hoveredNode.isFragmented ||
                    hoveredNode.isIdleHoarded) && (
                    <div className="flex flex-wrap gap-1 pt-0.5">
                      {hoveredNode.isStrandedByCpuOrRam && (
                        <span className="rounded bg-rose-500/20 px-1.5 py-0.5 text-[9px] text-rose-300">
                          CPU/RAM STRANDED
                        </span>
                      )}
                      {hoveredNode.isFragmented && (
                        <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-[9px] text-amber-300">
                          FRAGMENTED
                        </span>
                      )}
                      {hoveredNode.isIdleHoarded && (
                        <span className="rounded bg-rose-500/15 px-1.5 py-0.5 text-[9px] text-rose-200">
                          IDLE HOARDER
                        </span>
                      )}
                    </div>
                  )}
                  {hoveredXray && (
                    <div className="mt-1 rounded border border-violet-500/35 bg-violet-950/40 p-1.5 text-[10px]">
                      <div className="font-semibold text-violet-200">
                        X-Ray: {NODE_FIT_META[hoveredXray.code]?.label}
                      </div>
                      <div className="text-slate-300 leading-snug">
                        {hoveredXray.detail}
                      </div>
                    </div>
                  )}
                  <div className="text-[9px] text-slate-500 pt-0.5">
                    Click to inspect &amp; scroll grid to node
                  </div>
                </div>
              ) : (
                <div>
                  <div className="font-bold text-cyan-300">
                    {hovered.rack ? `${hovered.spine} / ${hovered.rack}` : hovered.spine}
                  </div>
                  <div className="text-slate-400 text-[10px]">
                    {hovered.rackCount} nodes · Click to filter grid
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
