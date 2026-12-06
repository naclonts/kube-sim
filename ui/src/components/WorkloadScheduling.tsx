import { FileCode2, LogOut } from "lucide-react";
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

export function WorkloadSchedulingDetails({ workload }: { workload: WorkloadItem }) {
  const details = workload.schedulingDetails;
  if (!details) return null;

  return (
    <section aria-label="Scheduling details" className="space-y-2 rounded border border-slate-800 bg-panel-950/70 p-2.5 text-[11px]">
      <h3 className="font-semibold text-slate-200">Scheduling details</h3>
      {details.conditions.length > 0 && (
        <dl className="space-y-1.5">
          {details.conditions.map((condition) => (
            <div key={condition.type}>
              <dt className="flex flex-wrap items-center gap-1.5">
                <span className={`${badge} ${muted}`}>{condition.type}={condition.status}</span>
                {condition.reason && <span className="text-slate-300">{condition.reason}</span>}
              </dt>
              {condition.message && <dd className="mt-0.5 whitespace-pre-wrap break-words text-slate-400">{condition.message}</dd>}
            </div>
          ))}
        </dl>
      )}
      {details.assignments.length > 0 && (
        <div className="space-y-1.5">
          <h4 className="text-slate-300">PodSet assignments</h4>
          {details.assignments.map((assignment) => (
            <div key={assignment.name} className="space-y-0.5">
              <p className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
                <span className="font-semibold text-slate-200">{assignment.name}</span>
                {Object.entries(assignment.flavors).map(([resource, flavor]) => (
                  <span key={resource} className="text-slate-400">{resource} → <span className="text-indigo-200">{flavor}</span></span>
                ))}
              </p>
              {assignment.topologyDomains.length > 0 && (
                <details className="text-slate-400">
                  <summary className="cursor-pointer">Topology placement ({assignment.topologyDomains.length} {assignment.topologyDomains.length === 1 ? "domain" : "domains"})</summary>
                  <ul className="mt-0.5 space-y-0.5 pl-4">
                    {assignment.topologyDomains.map(({ count, values }) => (
                      <li key={JSON.stringify(values)}>
                        {count} {count === 1 ? "pod" : "pods"} · {assignment.topologyLevels.map((level, i) => `${level}=${values[i]}`).join(" · ")}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </div>
          ))}
        </div>
      )}
      {details.objects.length > 0 && (
        <div className="space-y-1 border-t border-slate-800 pt-2">
          <h4 className="text-slate-300">Related objects</h4>
          <ul className="flex flex-wrap gap-1.5">
            {details.objects.map((object) => {
              const kind = object.kind === "Workload" && object.apiVersion.startsWith("kueue.x-k8s.io/")
                ? "Kueue Workload" : object.kind;
              return (
                <li key={`${object.apiVersion}/${object.kind}/${object.name}`} className="max-w-full">
                  <button type="button" aria-label={`View ${kind} ${object.name} YAML`} title={`${object.apiVersion}/${object.kind}`} onClick={() => clusterStore.openYaml({ kind: "workload", name: workload.workloadId, related: object })} className="inline-flex max-w-full items-center gap-1 rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-left text-[10px] text-amber-200 hover:bg-amber-500/20">
                    <FileCode2 className="h-3 w-3 shrink-0" />
                    <span className="break-all">{kind} · {object.name}</span>
                  </button>
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </section>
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
