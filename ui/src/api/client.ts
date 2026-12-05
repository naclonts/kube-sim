import type {
  ClusterSnapshot,
  HealthResponse,
  ScenariosResponse,
  WorkloadDiagnosis,
  YamlKind,
  YamlManifestResponse,
} from "../types/cluster";

export async function fetchYaml(
  kind: YamlKind,
  name: string,
  includeManagedFields: boolean,
  signal?: AbortSignal
): Promise<YamlManifestResponse> {
  const url = `/api/yaml/${kind}/${encodeURIComponent(name)}?include_managed_fields=${includeManagedFields}`;
  const res = await fetch(url, { signal });
  if (!res.ok) {
    throw new Error(`GET /api/yaml/${kind}/${name} failed (${res.status})`);
  }
  return (await res.json()) as YamlManifestResponse;
}

export async function fetchSnapshot(signal?: AbortSignal): Promise<ClusterSnapshot> {
  const res = await fetch("/api/snapshot", { signal });
  if (!res.ok) {
    throw new Error(`GET /api/snapshot failed (${res.status})`);
  }
  return (await res.json()) as ClusterSnapshot;
}

export async function fetchScenarios(signal?: AbortSignal): Promise<ScenariosResponse> {
  const res = await fetch("/api/scenarios", { signal });
  if (!res.ok) {
    throw new Error(`GET /api/scenarios failed (${res.status})`);
  }
  return (await res.json()) as ScenariosResponse;
}

export async function applyScenarioPreset(presetId: string): Promise<void> {
  const encoded = encodeURIComponent(presetId);
  const res = await fetch(`/api/scenarios/${encoded}/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
  });
  if (res.status === 404 || res.status === 405) {
    const fallback = await fetch(`/api/scenarios/${encoded}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
    });
    if (!fallback.ok) {
      const text = await fallback.text().catch(() => "");
      throw new Error(`POST /api/scenarios/${presetId} failed (${fallback.status}): ${text}`);
    }
    return;
  }
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    throw new Error(`POST /api/scenarios/${presetId}/apply failed (${res.status}): ${text}`);
  }
}

export async function fetchWorkloadDiagnosis(
  workloadId: string,
  signal?: AbortSignal
): Promise<WorkloadDiagnosis> {
  const encoded = encodeURIComponent(workloadId);
  const res = await fetch(`/api/diagnose/${encoded}`, { signal });
  if (!res.ok) {
    throw new Error(`GET /api/diagnose/${workloadId} failed (${res.status})`);
  }
  return (await res.json()) as WorkloadDiagnosis;
}

export async function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  const res = await fetch("/api/health", { signal });
  if (!res.ok) {
    throw new Error(`GET /api/health failed (${res.status})`);
  }
  return (await res.json()) as HealthResponse;
}

export function buildWsStreamUrl(): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}/ws/stream`;
}
