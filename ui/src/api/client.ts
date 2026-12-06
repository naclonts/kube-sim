import type {
  ClusterSnapshot,
  HealthResponse,
  NodeType,
  ScenarioApplyRequest,
  ScenariosResponse,
  SchedulingObjectRef,
  WorkloadCreateRequest,
  WorkloadForm,
  WorkloadDiagnosis,
  YamlKind,
  YamlManifestResponse,
} from "../types/cluster";

async function scenarioRequest<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, options);
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = payload?.detail;
    throw new Error(
      typeof detail === "string" ? detail :
        Array.isArray(detail) ? detail.map((entry) => entry.msg).filter(Boolean).join(" ") :
          `Request failed (${response.status}).`
    );
  }
  return payload as T;
}

export function createNode(name: string, type: NodeType): Promise<ClusterSnapshot> {
  return scenarioRequest("/api/nodes", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, type }),
  });
}

export function deleteNode(name: string): Promise<ClusterSnapshot> {
  return scenarioRequest(`/api/nodes/${encodeURIComponent(name)}`, { method: "DELETE" });
}

export function deleteWorkload(workloadId: string): Promise<ClusterSnapshot> {
  return scenarioRequest(`/api/workloads/${encodeURIComponent(workloadId)}`, {
    method: "DELETE",
  });
}

export function previewWorkload(workload: WorkloadCreateRequest): Promise<{ yaml: string; form: WorkloadForm | null }> {
  return scenarioRequest("/api/workloads/preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(workload),
  });
}

export function createWorkload(workload: WorkloadCreateRequest): Promise<{ workloadId: string }> {
  return scenarioRequest("/api/workloads", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(workload),
  });
}

export function exportScenario(): Promise<unknown> {
  return scenarioRequest("/api/scenarios/export");
}

export function importScenario(scenario: object): Promise<ClusterSnapshot> {
  return scenarioRequest("/api/scenarios/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(scenario),
  });
}

export async function fetchYaml(
  kind: YamlKind,
  name: string,
  includeManagedFields: boolean,
  signal?: AbortSignal,
  related?: SchedulingObjectRef,
): Promise<YamlManifestResponse> {
  const path = `/api/yaml/${kind}/${encodeURIComponent(name)}${related ? "/related" : ""}`;
  const query = new URLSearchParams({ include_managed_fields: String(includeManagedFields) });
  if (related) {
    query.set("api_version", related.apiVersion);
    query.set("kind", related.kind);
    query.set("name", related.name);
  }
  const url = `${path}?${query}`;
  const res = await fetch(url, { signal });
  if (!res.ok) {
    throw new Error(`GET ${path} failed (${res.status})`);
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

export async function applyScenarioPreset(
  presetId: string,
  options?: ScenarioApplyRequest
): Promise<void> {
  const encoded = encodeURIComponent(presetId);
  const body = JSON.stringify(options ?? {});
  const res = await fetch(`/api/scenarios/${encoded}/apply`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body,
  });
  if (res.status === 404 || res.status === 405) {
    const fallback = await fetch(`/api/scenarios/${encoded}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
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
