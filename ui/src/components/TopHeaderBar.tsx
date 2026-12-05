import {
  Activity,
  AlertTriangle,
  Cpu,
  FlaskConical,
  Loader2,
  Radio,
  RefreshCw,
  WifiOff,
} from "lucide-react";
import { clusterStore, useClusterStore } from "../store/clusterStore";

export function TopHeaderBar() {
  const connectionState = useClusterStore((s) => s.connectionState);
  const clusterConnected = useClusterStore((s) => s.clusterConnected);
  const offlinePreview = useClusterStore((s) => s.offlinePreview);
  const backendError = useClusterStore((s) => s.backendError);
  const activePreset = useClusterStore((s) => s.activePreset);
  const presets = useClusterStore((s) => s.presets);
  const seedingInProgress = useClusterStore((s) => s.seedingInProgress);
  const seedingMessage = useClusterStore((s) => s.seedingMessage);
  const seq = useClusterStore((s) => s.seq);
  const nodeCount = useClusterStore((s) => s.metrics.nodeCount);
  const activeView = useClusterStore((s) => s.activeView);

  return (
    <header className="shrink-0 border-b border-slate-800/90 bg-panel-900/95 backdrop-blur px-3.5 py-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        {/* Left: Mission-Control Brand + Telemetry Status */}
        <div className="flex items-center gap-3">
          <div className="flex items-center gap-2">
            <div className="flex h-7 w-7 items-center justify-center rounded-md bg-cyan-500/15 border border-cyan-400/35 text-cyan-300 shadow-sm shadow-cyan-950">
              <Cpu className="h-4 w-4" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <span className="font-mono text-sm font-bold tracking-tight text-slate-100">
                  kube-sim
                </span>
                <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] font-medium uppercase tracking-wider text-cyan-300 border border-slate-700/80">
                  GPU Fleet Observatory
                </span>
              </div>
            </div>
          </div>

          <div className="h-4 w-px bg-slate-800 hidden sm:block" />

          {/* View Switcher */}
          <div role="tablist" aria-label="View" className="flex rounded-md border border-slate-800 bg-panel-950 p-0.5 font-mono text-[11px]">
            {([
              ["nodes", "Nodes & Topology"],
              ["workloads", "Workloads"],
            ] as const).map(([v, label]) => (
              <button
                key={v}
                type="button"
                role="tab"
                aria-selected={activeView === v}
                onClick={() => clusterStore.setActiveView(v)}
                className={`rounded px-2.5 py-1 transition ${
                  activeView === v
                    ? "bg-cyan-500/20 text-cyan-100 font-semibold"
                    : "text-slate-400 hover:text-slate-200"
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="h-4 w-px bg-slate-800 hidden sm:block" />

          {/* Connection Status Badge */}
          {connectionState === "live" && (
            <div className="flex items-center gap-2 rounded-md border border-slate-800 bg-panel-950/90 px-2.5 py-1 text-xs">
              <span className="relative flex h-2 w-2">
                <span
                  className={`animate-ping absolute inline-flex h-full w-full rounded-full opacity-75 ${
                    clusterConnected ? "bg-emerald-400" : "bg-amber-400"
                  }`}
                />
                <span
                  className={`relative inline-flex rounded-full h-2 w-2 ${
                    clusterConnected ? "bg-emerald-500" : "bg-amber-500"
                  }`}
                />
              </span>
              <span className="font-mono text-[11px] font-medium text-slate-200">
                {clusterConnected ? "KWOK LIVE" : "API UP · KWOK WAITING"}
              </span>
              <span className="font-mono text-[10px] text-slate-500 tabular-nums">
                1Hz · #{seq}
              </span>
            </div>
          )}

          {connectionState === "connecting" && (
            <div className="flex items-center gap-1.5 rounded-md border border-sky-500/30 bg-sky-500/10 px-2.5 py-1 text-[11px] font-mono text-sky-300">
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              <span>Connecting to /ws/stream...</span>
            </div>
          )}

          {connectionState === "reconnecting" && (
            <div className="flex items-center gap-1.5 rounded-md border border-amber-500/35 bg-amber-500/10 px-2.5 py-1 text-[11px] font-mono text-amber-300">
              <Radio className="h-3.5 w-3.5 animate-pulse" />
              <span>Reconnecting WS...</span>
            </div>
          )}

          {connectionState === "backend-unreachable" && (
            <div className="flex items-center gap-2 rounded-md border border-rose-500/40 bg-rose-500/10 px-2.5 py-1 text-[11px] text-rose-200">
              <WifiOff className="h-3.5 w-3.5 text-rose-400 shrink-0" />
              <span className="font-mono">Backend :8765 Unreachable</span>
              <button
                type="button"
                onClick={() => clusterStore.retryLiveConnection()}
                className="inline-flex items-center gap-1 rounded bg-slate-800 hover:bg-slate-700 px-1.5 py-0.5 font-mono text-[10px] text-slate-200 border border-slate-700 transition"
                title={backendError ?? "Retry live backend"}
              >
                <RefreshCw className="h-2.5 w-2.5" />
                Retry
              </button>
              <button
                type="button"
                onClick={() => clusterStore.setOfflinePreview(true, "default-500")}
                className="inline-flex items-center gap-1 rounded bg-amber-500/20 hover:bg-amber-500/30 px-2 py-0.5 font-mono text-[10px] font-semibold text-amber-200 border border-amber-400/40 transition"
              >
                <FlaskConical className="h-3 w-3" />
                Offline Preview
              </button>
            </div>
          )}

          {offlinePreview && (
            <div className="flex items-center gap-2 rounded-md border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-[11px] text-amber-200">
              <FlaskConical className="h-3.5 w-3.5 text-amber-400" />
              <span className="font-mono font-semibold">
                OFFLINE SIMULATOR PREVIEW ({nodeCount.toLocaleString()} nodes)
              </span>
              <button
                type="button"
                onClick={() => clusterStore.setOfflinePreview(false)}
                className="inline-flex items-center gap-1 rounded bg-emerald-500/20 hover:bg-emerald-500/30 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-200 border border-emerald-400/40 transition"
              >
                <Activity className="h-3 w-3" />
                Connect Live Backend
              </button>
            </div>
          )}
        </div>

        {/* Right: Scenario Preset Selector & Seeding Progress */}
        <div className="flex flex-wrap items-center gap-2">
          {seedingInProgress && (
            <div className="flex items-center gap-1.5 rounded-md border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-1 text-[11px] font-mono text-cyan-200 animate-pulse">
              <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-300" />
              <span>{seedingMessage ?? "Re-seeding KWOK topology..."}</span>
            </div>
          )}

          {backendError && connectionState === "live" && (
            <div
              className="flex items-center gap-1 rounded border border-rose-500/40 bg-rose-500/10 px-2 py-0.5 text-[11px] text-rose-300 max-w-xs truncate"
              title={backendError}
            >
              <AlertTriangle className="h-3 w-3 shrink-0" />
              <span className="truncate">{backendError}</span>
            </div>
          )}

          <div className="flex items-center gap-1 rounded-lg border border-slate-800 bg-panel-950 p-0.5">
            <span className="px-2 font-mono text-[10px] uppercase tracking-wider text-slate-400">
              Scenario
            </span>
            {presets.map((preset) => {
              const isActive = activePreset === preset.presetId;
              return (
                <button
                  key={preset.presetId}
                  type="button"
                  disabled={seedingInProgress}
                  onClick={() => void clusterStore.switchScenarioPreset(preset.presetId)}
                  title={`${preset.title} — ${preset.description}`}
                  className={`rounded-md px-2.5 py-1 font-mono text-[11px] transition flex items-center gap-1.5 ${
                    isActive
                      ? "bg-cyan-500/20 text-cyan-200 border border-cyan-400/45 font-semibold shadow-sm"
                      : "text-slate-400 hover:text-slate-200 hover:bg-slate-800/70 border border-transparent"
                  } ${seedingInProgress ? "opacity-50 cursor-not-allowed" : ""}`}
                >
                  <span>{preset.presetId}</span>
                  <span
                    className={`text-[9px] px-1 rounded ${
                      isActive
                        ? "bg-cyan-400/20 text-cyan-200"
                        : "bg-slate-800 text-slate-400"
                    }`}
                  >
                    {preset.nodeCount}n
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      </div>
    </header>
  );
}
