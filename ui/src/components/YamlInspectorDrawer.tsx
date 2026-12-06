import { Check, Copy, FileCode2, Loader2, Search, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fetchYaml } from "../api/client";
import { clusterStore, useClusterStore } from "../store/clusterStore";
import type { YamlManifestResponse, YamlTarget } from "../types/cluster";
import { toYaml } from "../utils/yaml";

const KIND_LABEL = { node: "v1/Node", pod: "v1/Pod", workload: "v1/Pod[]" } as const;

function resolveKindBadge(kind: YamlTarget["kind"], manifest: YamlManifestResponse | null): string {
  if (kind !== "workload" || !manifest) return KIND_LABEL[kind];
  const firstDoc = manifest.yaml.split(/\n---\n/)[0] ?? "";
  const kindMatch = /^kind:\s*(\S+)/m.exec(firstDoc);
  const apiMatch = /^apiVersion:\s*(\S+)/m.exec(firstDoc);
  const firstKind = kindMatch?.[1];
  if (firstKind && firstKind !== "Pod") {
    return apiMatch?.[1] ? `${apiMatch[1]}/${firstKind} + Pods` : `${firstKind} + Pods`;
  }
  return KIND_LABEL.workload;
}

// Offline preview has no backend, so synthesize a plausible manifest from the snapshot.
function synthesizeOffline(target: YamlTarget): YamlManifestResponse {
  const st = clusterStore.getState();
  if (target.kind === "node") {
    const n = clusterStore.getNodeByName(target.name);
    const doc = {
      apiVersion: "v1",
      kind: "Node",
      metadata: {
        name: target.name,
        labels: { "topology.kubernetes.io/zone": n?.zone ?? "", "kube-sim.io/rack": n?.rack ?? "" },
      },
      spec: { taints: n && n.gpuLines.length ? [{ key: "nvidia.com/gpu", effect: "NoSchedule" }] : [] },
      status: {
        allocatable: { cpu: n?.cpuCapacityCores ?? 0, "nvidia.com/gpu": n?.totalGpuEquivalents ?? 0 },
        conditions: [{ type: "Ready", status: n?.ready ? "True" : "False" }],
      },
    };
    return { kind: "Node", name: target.name, namespace: null, yaml: toYaml(doc), highlights: ["metadata.labels", "spec.taints", "status.allocatable", "status.conditions"] };
  }
  const wl =
    target.kind === "workload"
      ? st.workloads.find((w) => w.workloadId === target.name)
      : st.workloads.find((w) => w.pods.some((p) => p.name === target.name));
  const pod = (name: string, nodeName: string | null) => ({
    apiVersion: "v1",
    kind: "Pod",
    metadata: { name, namespace: "kube-sim-workloads", labels: { "kube-sim.io/workload-id": wl?.workloadId ?? "" } },
    spec: {
      nodeName,
      containers: [{ name: "main", resources: { requests: { cpu: wl?.perPodCpuCores ?? 0, [wl?.gpuResourceName ?? "nvidia.com/gpu"]: wl?.perPodGpuRequest ?? 0 } } }],
    },
  });
  if (target.kind === "pod") {
    const p = wl?.pods.find((x) => x.name === target.name);
    return { kind: "Pod", name: target.name, namespace: "kube-sim-workloads", yaml: toYaml(pod(target.name, p?.nodeName ?? null)), highlights: ["metadata.labels", "spec.containers"] };
  }
  const docs = (wl?.pods ?? []).map((p) => toYaml(pod(p.name, p.nodeName)));
  return {
    kind: "Workload",
    name: target.name,
    namespace: "kube-sim-workloads",
    yaml: docs.join("---\n"),
    highlights: ["metadata.labels", "spec.containers"],
  };
}

// "spec.taints" -> index of the `taints:` line nested after a `spec:` line.
function findPathLine(lines: string[], path: string): number {
  let from = 0;
  let found = -1;
  for (const part of path.split(".")) {
    const re = new RegExp(`^\\s*${part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}:`);
    let hit = -1;
    for (let i = from; i < lines.length; i++) {
      if (re.test(lines[i])) {
        hit = i;
        break;
      }
    }
    if (hit < 0) return found;
    found = hit;
    from = hit + 1;
  }
  return found;
}

function colorize(line: string): JSX.Element {
  if (line.trim() === "---") return <span className="text-slate-500">{line}</span>;
  const m = /^(\s*(?:- )?)([^:#]+?)(:)(\s.*)?$/.exec(line);
  if (!m) return <span className="text-emerald-300">{line}</span>;
  const [, lead, key, colon, rest = ""] = m;
  const keyClass = /nvidia\.com|taints|tolerations|schedulingGates/.test(key) ? "text-amber-300" : "text-cyan-300";
  const v = rest.trim();
  const valClass = /^(true|false|null)$/.test(v) ? "text-violet-300" : /^-?\d/.test(v) ? "text-sky-300" : /Unschedulable/.test(v) ? "text-rose-300" : "text-emerald-300";
  return (
    <>
      <span className="text-slate-500">{lead}</span>
      <span className={keyClass}>{key}</span>
      <span className="text-slate-500">{colon}</span>
      <span className={valClass}>{rest}</span>
    </>
  );
}

export function YamlInspectorDrawer() {
  const target = useClusterStore((s) => s.yamlTarget);
  const offline = useClusterStore((s) => s.offlinePreview);
  const [manifest, setManifest] = useState<YamlManifestResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [managed, setManaged] = useState(false);
  const [copied, setCopied] = useState(false);
  const [commandCopied, setCommandCopied] = useState(false);
  const [query, setQuery] = useState("");
  const [flash, setFlash] = useState<number | null>(null);
  const lineRefs = useRef<Array<HTMLDivElement | null>>([]);

  useEffect(() => {
    if (!target) return;
    setManifest(null);
    setError(null);
    setQuery("");
    setCommandCopied(false);
    if (offline) {
      setLoading(false);
      if (target.related) {
        setError("Related object YAML is unavailable in offline preview.");
      } else {
        setManifest(synthesizeOffline(target));
      }
      return;
    }
    const ac = new AbortController();
    setLoading(true);
    fetchYaml(target.kind, target.name, managed, ac.signal, target.related)
      .then(setManifest)
      .catch((e: unknown) => {
        if (!ac.signal.aborted) setError(e instanceof Error ? e.message : "Failed to load YAML");
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => ac.abort();
  }, [target, managed, offline]);

  const lines = useMemo(() => (manifest ? manifest.yaml.replace(/\n$/, "").split("\n") : []), [manifest]);
  const q = query.trim().toLowerCase();

  const jump = useCallback(
    (path: string) => {
      const idx = findPathLine(lines, path);
      if (idx < 0) return;
      lineRefs.current[idx]?.scrollIntoView({ block: "center", behavior: "smooth" });
      setFlash(idx);
      window.setTimeout(() => setFlash(null), 1400);
    },
    [lines]
  );

  const copy = useCallback(async () => {
    if (!manifest) return;
    try {
      await navigator.clipboard.writeText(manifest.yaml);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard unavailable */
    }
  }, [manifest]);

  if (!target) return null;

  const related = target.related;
  const name = related?.name ?? target.name;
  const kindBadge = related ? `${related.apiVersion}/${related.kind}` : resolveKindBadge(target.kind, manifest);
  const namespace = related?.namespace ?? manifest?.namespace;
  const command = related?.kind === "Workload" && related.apiVersion.startsWith("kueue.x-k8s.io/") && namespace
    ? `kubectl -n ${namespace} describe workloads.kueue.x-k8s.io ${name}`
    : null;

  return (
    <div role="dialog" aria-label={`YAML Inspector: ${name}`} className="fixed inset-y-0 right-0 z-50 w-full max-w-2xl border-l border-slate-600 bg-panel-950 shadow-2xl flex flex-col">
      <div className="flex items-center justify-between gap-2 border-b border-slate-800 px-4 py-2.5">
        <div className="flex min-w-0 items-center gap-2">
          <FileCode2 className="h-4 w-4 text-amber-300 shrink-0" />
          <span className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[10px] text-amber-200">{kindBadge}</span>
          <h2 className="truncate font-mono text-sm font-bold text-slate-100">{name}</h2>
          {namespace && <span className="font-mono text-[10px] text-slate-500">ns/{namespace}</span>}
        </div>
        <div className="flex items-center gap-1.5">
          <label className="flex items-center gap-1 font-mono text-[10px] text-slate-400">
            <input type="checkbox" checked={managed} disabled={offline} onChange={(e) => setManaged(e.target.checked)} />
            managedFields
          </label>
          <button type="button" onClick={() => void copy()} disabled={!manifest} className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-200 hover:bg-slate-800 disabled:opacity-40">
            {copied ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
            {copied ? "Copied" : "Copy"}
          </button>
          <button type="button" aria-label="Close YAML Inspector" onClick={() => clusterStore.openYaml(null)} className="rounded border border-slate-700 bg-slate-900 p-1 text-slate-400 hover:text-white">
            <X className="h-4 w-4" />
          </button>
        </div>
      </div>

      <div className="space-y-2 border-b border-slate-800 px-4 py-2">
        {command && (
          <button type="button" title={command} onClick={async () => {
            try {
              await navigator.clipboard.writeText(command);
              setCommandCopied(true);
            } catch {
              /* clipboard unavailable */
            }
          }} className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[10px] text-slate-200 hover:bg-slate-800">
            {commandCopied ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
            {commandCopied ? "Copied command" : "Copy kubectl command"}
          </button>
        )}
        <div className="flex items-center gap-1.5 rounded border border-slate-800 bg-slate-900 px-2 py-1">
          <Search className="h-3 w-3 text-slate-500" />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search YAML..." className="w-full bg-transparent font-mono text-[11px] text-slate-200 outline-none" />
        </div>
        {manifest && manifest.highlights.length > 0 && (
          <div className="flex flex-wrap gap-1">
            {manifest.highlights.map((h) => (
              <button key={h} type="button" onClick={() => jump(h)} className="rounded border border-cyan-500/35 bg-cyan-500/10 px-1.5 py-0.5 font-mono text-[10px] text-cyan-200 hover:bg-cyan-500/20">
                {h}
              </button>
            ))}
          </div>
        )}
      </div>

      <div className="flex-1 overflow-auto bg-panel-950 py-2 font-mono text-[11px] leading-5">
        {loading && (
          <div className="flex items-center gap-2 px-4 text-slate-400">
            <Loader2 className="h-3.5 w-3.5 animate-spin" /> Loading manifest...
          </div>
        )}
        {error && <div className="px-4 text-rose-300">{error}</div>}
        {lines.map((line, i) => (
          <div
            key={i}
            ref={(el) => {
              lineRefs.current[i] = el;
            }}
            className={`flex whitespace-pre px-2 ${flash === i ? "bg-amber-400/25" : q && line.toLowerCase().includes(q) ? "bg-sky-400/15" : ""}`}
          >
            <span className="w-10 shrink-0 select-none pr-3 text-right text-slate-600">{i + 1}</span>
            <span>{colorize(line)}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
