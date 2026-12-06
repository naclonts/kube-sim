import { LogOut } from "lucide-react";
import { clusterStore, useClusterStore } from "../store/clusterStore";
import type { WorkloadItem } from "../types/cluster";
import { controllerBadgeLabel, isPartialDeadlock } from "../utils/format";

const badge = "rounded border px-1.5 py-0.5 font-mono text-[10px]";
const muted = "border-slate-700 bg-slate-800/70 text-slate-300";
const waiting = "border-amber-500/40 bg-amber-500/10 text-amber-200";
const ready = "border-emerald-500/40 bg-emerald-500/10 text-emerald-200";
const queue = "border-indigo-500/40 bg-indigo-500/10 text-indigo-200";

export function WorkloadSchedulingBadges({ workload }: { workload: WorkloadItem }) {
  const { admissionStatus, queueName, schedulerStrategy, runningPods, totalPods } = workload;
  const controller = controllerBadgeLabel(workload.controllerKind);
  const topology = workload.requiredRackTopology ? "single rack" : workload.requiredSpine;
  const admitted = admissionStatus === "Admitted" || admissionStatus === "GangScheduled";

  return (
    <>
      {controller && <span className={`${badge} ${muted}`} title={workload.controllerKind}>{controller}</span>}
      {schedulerStrategy === "raw" && isPartialDeadlock(workload) && (
        <span className={`${badge} ${waiting}`}>Partial Deadlock ({runningPods}/{totalPods} Running)</span>
      )}
      {schedulerStrategy === "k8s-native" && workload.isGang && (
        <span className={`${badge} ${admitted ? ready : waiting}`}>
          {admitted ? `PodGroup Scheduled (${runningPods}/${totalPods})` : `PodGroup ${runningPods}/${totalPods} Ready`}
        </span>
      )}
      {schedulerStrategy === "kueue" && (queueName || admissionStatus) && (
        <span className={`${badge} ${admitted ? ready : queue}`}>
          {[queueName, admissionStatus].filter(Boolean).join(" · ")}
        </span>
      )}
      {schedulerStrategy === "kueue" && queueName && topology && (
        <span className={`${badge} ${queue}`}>TAS · {topology}</span>
      )}
    </>
  );
}

export function KueueQuotaStrip() {
  const strategy = useClusterStore((state) => state.activeStrategy);
  const queues = useClusterStore((state) => state.queues);
  if (strategy !== "kueue" || queues.length === 0) return null;

  const cohort = queues.find((entry) => entry.cohort)?.cohort;
  return (
    <details open className="rounded-md border border-indigo-500/25 bg-indigo-500/5 px-2 py-1.5 font-mono text-[10px]">
      <summary className="cursor-pointer font-semibold text-indigo-200">
        Kueue Queues{cohort ? ` · ${cohort}` : ""}
      </summary>
      <div className="mt-1.5 grid gap-1 sm:grid-cols-3">
        {queues.map((entry) => (
          <div key={entry.name} className="flex min-w-0 flex-col rounded border border-slate-800 bg-panel-950 px-1.5 py-1" title={entry.localQueueName}>
            <span className="font-semibold text-slate-200">{entry.name}</span>
            <span className="tabular-nums text-slate-300">
              {entry.quotaGpuAllocated.toLocaleString()} / {entry.quotaGpuNominal.toLocaleString()} GPUs
            </span>
            <span className={entry.borrowedGpu > 0 ? "text-amber-200" : "text-slate-400"}>
              {entry.borrowedGpu.toLocaleString()} borrowed
            </span>
            <span className="text-slate-400">
              {entry.admittedWorkloads} admitted · {entry.pendingWorkloads} queued
            </span>
          </div>
        ))}
      </div>
    </details>
  );
}

export function EvictWorkloadButton({ workload }: { workload: WorkloadItem }) {
  const available = useClusterStore((state) =>
    (state.connectionState === "live" || state.connectionState === "offline-preview") &&
    !state.scenarioBusy && !state.seedingInProgress);
  const hoarder = workload.utilProfile === "idle-hoarder";

  return (
    <button
      type="button"
      aria-label={`Evict Workload ${workload.workloadId}`}
      title={`Evict Workload ${workload.workloadId}`}
      disabled={!available}
      onClick={(event) => {
        event.stopPropagation();
        void clusterStore.evictWorkload(workload.workloadId);
      }}
      className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] hover:border-rose-500/60 hover:text-rose-200 disabled:opacity-50 ${hoarder ? "border-rose-500/45 bg-rose-500/10 text-rose-300" : "border-slate-700 bg-panel-950 text-slate-400"}`}
    >
      <LogOut className="h-3 w-3" aria-hidden="true" />
      Evict
    </button>
  );
}
