import { useSyncExternalStore } from "react";
import {
  applyScenarioPreset,
  buildWsStreamUrl,
  createNode,
  deleteNode,
  deleteWorkload,
  exportScenario,
  fetchScenarios,
  fetchSnapshot,
  fetchWorkloadDiagnosis,
  importScenario,
} from "../api/client";
import {
  computeClusterMetricsFromNodes,
  createOfflineNode,
  describeOfflineWorkload,
  evictOfflineWorkload,
  evaluateOfflineWorkloadDiagnosis,
  generateOfflineSnapshot,
  OFFLINE_PRESETS,
  OFFLINE_STRATEGIES,
  reconcileOfflineGangs,
  stepOfflineTick,
  summarizeOfflineQueues,
} from "../mock/offlineSimulator";
import type {
  CanvasColorMode,
  ClusterMetrics,
  ClusterSnapshot,
  ConnectionState,
  NodeFilterState,
  NodeFitCode,
  NodeFitEvaluation,
  NodeSnapshot,
  NodeType,
  ScenarioApplyRequest,
  ScenarioPresetInfo,
  ServerWsMessage,
  TickWsMessage,
  WorkloadDiagnosis,
  YamlTarget,
} from "../types/cluster";
import { downloadScenario, isOfflineScenario, readScenarioFile } from "../utils/scenarioFile";
import { STRATEGY_META } from "../utils/format";

export type ActiveView = "nodes" | "workloads";

const EMPTY_METRICS: ClusterMetrics = {
  nodeCount: 0,
  gpuNodeCount: 0,
  cpuOnlyNodeCount: 0,
  totalGpuEquivalents: 0,
  allocatedGpuEquivalents: 0,
  freeGpuEquivalents: 0,
  gpuAllocationPct: 0,
  gpuComputeUtilPct: 0,
  gpuVramUtilPct: 0,
  idleAllocatedWastePct: 0,
  cpuAllocationPct: 0,
  cpuUtilPct: 0,
  ramAllocationPct: 0,
  ramUtilPct: 0,
  expectedFragmentedGpus: 0,
  fragmentationIndexPct: 0,
  strandedGpus: 0,
  idleHoardedGpus: 0,
  effectiveGoodputScore: 0,
  totalHourlyCostUsd: 0,
  runningPods: 0,
  pendingPods: 0,
  unschedulablePods: 0,
  unschedulableByCategory: {},
  skuBreakdown: [],
};

const DEFAULT_FILTERS: NodeFilterState = {
  search: "",
  quickFilter: "all",
  sku: "all",
  mode: "all",
  spine: null,
  rack: null,
  xrayCode: null,
  sortBy: "topology",
};

export interface ClusterStoreState {
  connectionState: ConnectionState;
  backendError: string | null;
  offlinePreview: boolean;

  seq: number;
  timestampMs: number;
  clusterConnected: boolean;
  activePreset: string | null;
  activeStrategy: ClusterSnapshot["activeStrategy"];
  scoringProfile: ClusterSnapshot["scoringProfile"];
  seedingInProgress: boolean;
  seedingMessage: string | null;
  scenarioBusy: boolean;
  scenarioMessage: string | null;
  scenarioError: string | null;

  presets: ScenarioPresetInfo[];
  strategies: ClusterSnapshot["strategies"];
  queues: ClusterSnapshot["queues"];
  metrics: ClusterMetrics;
  nodes: NodeSnapshot[];
  workloads: ClusterSnapshot["workloads"];

  // Structural version (changes only when nodes/workloads array changes)
  snapshotVersion: number;
  // Live telemetry version (changes on every 1 Hz tick or snapshot)
  tickVersion: number;

  // Canvas & Filter state
  canvasColorMode: CanvasColorMode;
  priorColorMode: CanvasColorMode;
  filters: NodeFilterState;

  // Selection, Scroll & Inspector state
  inspectedNodeName: string | null;
  scrollTargetNodeName: string | null;
  scrollRequestSeq: number;

  // Top-level view, YAML inspector target and workload focus (Workloads view)
  activeView: ActiveView;
  yamlTarget: YamlTarget | null;
  focusedWorkloadId: string | null;
  focusRequestSeq: number;
  // X-Ray Workload Diagnosis state
  selectedWorkloadId: string | null;
  diagnosisLoading: boolean;
  diagnosisError: string | null;
  diagnosis: WorkloadDiagnosis | null;
  diagnosisByNode: ReadonlyMap<string, NodeFitEvaluation>;
}

export class ClusterStore {
  private state: ClusterStoreState;
  private listeners = new Set<() => void>();
  private nodeIndexByName = new Map<string, number>();
  private snapshotReceived = false;

  private ws: WebSocket | null = null;
  private reconnectTimer: number | null = null;
  private reconnectAttempt = 0;
  private started = false;

  private offlineTimer: number | null = null;
  private offlineTickCounter = 1;
  private diagnosisAbort: AbortController | null = null;

  constructor() {
    this.state = {
      connectionState: "connecting",
      backendError: null,
      offlinePreview: false,

      seq: 0,
      timestampMs: Date.now(),
      clusterConnected: false,
      activePreset: null,
      activeStrategy: "kueue",
      scoringProfile: "spread",
      seedingInProgress: false,
      seedingMessage: null,
      scenarioBusy: false,
      scenarioMessage: null,
      scenarioError: null,

      presets: OFFLINE_PRESETS,
      strategies: OFFLINE_STRATEGIES,
      queues: [],
      metrics: EMPTY_METRICS,
      nodes: [],
      workloads: [],

      snapshotVersion: 0,
      tickVersion: 0,

      canvasColorMode: "util-vs-alloc",
      priorColorMode: "util-vs-alloc",
      filters: { ...DEFAULT_FILTERS },

      inspectedNodeName: null,
      scrollTargetNodeName: null,
      scrollRequestSeq: 0,

      activeView: "nodes",
      yamlTarget: null,
      focusedWorkloadId: null,
      focusRequestSeq: 0,
      selectedWorkloadId: null,
      diagnosisLoading: false,
      diagnosisError: null,
      diagnosis: null,
      diagnosisByNode: new Map(),
    };
  }

  getState = (): ClusterStoreState => this.state;

  getNodeByName = (name: string | null): NodeSnapshot | undefined => {
    if (!name) return undefined;
    const idx = this.nodeIndexByName.get(name);
    return idx !== undefined ? this.state.nodes[idx] : undefined;
  };

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  private emit(patch: Partial<ClusterStoreState>): void {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((l) => l());
  }

  // Starts live backend connection (/api/snapshot + /api/scenarios + /ws/stream)
  start(): void {
    if (this.started) return;
    this.started = true;
    if (!this.state.offlinePreview) {
      void this.bootstrapRestAndWs();
    }
  }

  stop(): void {
    this.started = false;
    this.clearReconnectTimer();
    this.stopOfflineLoop();
    if (this.ws) {
      this.ws.onclose = null;
      this.ws.onerror = null;
      this.ws.onmessage = null;
      this.ws.close();
      this.ws = null;
    }
  }

  private clearReconnectTimer(): void {
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  private async bootstrapRestAndWs(): Promise<void> {
    if (this.state.offlinePreview) return;

    this.connectWebSocket();

    try {
      const [scenariosRes, snapshotRes] = await Promise.allSettled([
        fetchScenarios(),
        fetchSnapshot(),
      ]);

      if (this.state.offlinePreview) return;

      if (scenariosRes.status === "fulfilled") {
        this.emit({
          presets: scenariosRes.value.presets.length > 0 ? scenariosRes.value.presets : this.state.presets,
          strategies: scenariosRes.value.strategies ?? this.state.strategies,
        });
      }

      if (snapshotRes.status === "fulfilled") {
        // Only apply REST snapshot if WS hasn't already delivered a newer seq
        if (!this.snapshotReceived || snapshotRes.value.seq > this.state.seq) {
          this.applySnapshot(snapshotRes.value);
        }
      } else if (!this.snapshotReceived && (!this.ws || this.ws.readyState !== WebSocket.OPEN)) {
        this.emit({
          connectionState: "backend-unreachable",
          backendError:
            snapshotRes.reason instanceof Error
              ? snapshotRes.reason.message
              : "Backend unreachable on 127.0.0.1:8765",
        });
      }
    } catch (err) {
      if (!this.state.offlinePreview && !this.snapshotReceived) {
        this.emit({
          connectionState: "backend-unreachable",
          backendError:
            err instanceof Error ? err.message : "Backend unreachable",
        });
      }
    }
  }

  private connectWebSocket(): void {
    if (this.state.offlinePreview || !this.started) return;
    this.clearReconnectTimer();

    if (this.ws) {
      try {
        this.ws.onclose = null;
        this.ws.close();
      } catch {
        // ignore close error
      }
      this.ws = null;
    }

    let ws: WebSocket;
    try {
      ws = new WebSocket(buildWsStreamUrl());
    } catch (err) {
      this.scheduleReconnect(
        err instanceof Error ? err.message : "WebSocket creation failed"
      );
      return;
    }

    this.ws = ws;

    ws.onopen = () => {
      if (this.state.offlinePreview) {
        ws.close();
        return;
      }
      this.reconnectAttempt = 0;
      this.emit({
        connectionState: "live",
        backendError: null,
      });
      void this.refreshScenariosQuietly();
    };

    ws.onmessage = (event) => {
      if (this.state.offlinePreview) return;
      try {
        const msg = JSON.parse(String(event.data)) as ServerWsMessage;
        this.handleWsMessage(msg);
      } catch {
        // Ignore malformed frame
      }
    };

    ws.onerror = () => {
      // Handled in onclose
    };

    ws.onclose = () => {
      if (this.ws === ws) {
        this.ws = null;
      }
      if (!this.started || this.state.offlinePreview) return;
      this.scheduleReconnect("WebSocket stream disconnected");
    };
  }

  private scheduleReconnect(reason: string): void {
    if (!this.started || this.state.offlinePreview) return;
    this.clearReconnectTimer();
    this.reconnectAttempt += 1;
    const delayMs = Math.min(3000, 600 * Math.pow(1.5, Math.min(4, this.reconnectAttempt - 1)));

    this.emit({
      connectionState:
        this.snapshotReceived ? "reconnecting" : "backend-unreachable",
      backendError: reason,
    });

    this.reconnectTimer = window.setTimeout(() => {
      this.reconnectTimer = null;
      if (!this.started || this.state.offlinePreview) return;
      if (!this.snapshotReceived) {
        void this.bootstrapRestAndWs();
      } else {
        this.connectWebSocket();
      }
    }, delayMs);
  }

  private async refreshScenariosQuietly(): Promise<void> {
    try {
      const res = await fetchScenarios();
      if (!this.state.offlinePreview && res.presets.length > 0) {
        this.emit({ presets: res.presets, strategies: res.strategies ?? this.state.strategies });
      }
    } catch {
      // keep existing presets metadata
    }
  }

  handleWsMessage(msg: ServerWsMessage): void {
    if (msg.type === "snapshot") {
      this.applySnapshot(msg.snapshot);
    } else if (msg.type === "tick") {
      this.applyTick(msg);
    } else if (msg.type === "seeding_status") {
      this.emit({
        seedingInProgress: msg.seedingInProgress,
        seedingMessage: msg.message || null,
        scenarioMessage: msg.seedingInProgress ? null : msg.message || null,
      });
    }
  }

  applySnapshot(snapshot: ClusterSnapshot): void {
    this.snapshotReceived = true;
    const idxMap = new Map<string, number>();
    const nodes = snapshot.nodes;
    for (let i = 0; i < nodes.length; i++) {
      idxMap.set(nodes[i].name, i);
    }
    this.nodeIndexByName = idxMap;

    const inspectedStillExists =
      this.state.inspectedNodeName && idxMap.has(this.state.inspectedNodeName)
        ? this.state.inspectedNodeName
        : null;

    const selectedWlStillExists =
      this.state.selectedWorkloadId &&
      snapshot.workloads.some((w) => w.workloadId === this.state.selectedWorkloadId)
        ? this.state.selectedWorkloadId
        : null;

    const patch: Partial<ClusterStoreState> = {
      connectionState: this.state.offlinePreview ? "offline-preview" : "live",
      backendError: null,
      seq: snapshot.seq,
      timestampMs: snapshot.timestampMs,
      clusterConnected: snapshot.clusterConnected,
      activePreset: snapshot.activePreset,
      activeStrategy: snapshot.activeStrategy ?? this.state.activeStrategy,
      scoringProfile: snapshot.scoringProfile ?? this.state.scoringProfile,
      strategies: snapshot.strategies ?? this.state.strategies,
      queues: snapshot.queues ?? [],
      seedingInProgress: snapshot.seedingInProgress,
      seedingMessage: snapshot.seedingInProgress ? this.state.seedingMessage : null,
      metrics: snapshot.metrics,
      nodes,
      workloads: snapshot.workloads,
      snapshotVersion: this.state.snapshotVersion + 1,
      tickVersion: this.state.tickVersion + 1,
      inspectedNodeName: inspectedStillExists,
    };

    const workloadExists = (id: string) => snapshot.workloads.some((w) => w.workloadId === id);
    const { focusedWorkloadId, yamlTarget } = this.state;
    if (focusedWorkloadId && !workloadExists(focusedWorkloadId)) patch.focusedWorkloadId = null;
    if (yamlTarget?.kind === "workload" && !workloadExists(yamlTarget.name)) patch.yamlTarget = null;

    if (!selectedWlStillExists && this.state.selectedWorkloadId) {
      patch.selectedWorkloadId = null;
      patch.diagnosis = null;
      patch.diagnosisByNode = new Map();
      patch.diagnosisError = null;
      patch.diagnosisLoading = false;
      if (this.state.canvasColorMode === "xray") {
        patch.canvasColorMode = this.state.priorColorMode;
      }
      if (this.state.filters.xrayCode) {
        patch.filters = { ...this.state.filters, xrayCode: null };
      }
    }

    this.emit(patch);

    // Refresh active X-Ray evaluation when structural snapshot updates
    if (selectedWlStillExists) {
      void this.selectWorkloadForXRay(selectedWlStillExists, true);
    }
  }

  // O(N) in-place utilization mutation for 1 Hz 5,000-node ticks (< 2ms, zero node object allocations)
  applyTick(payload: Omit<TickWsMessage, "type">): void {
    const nodes = this.state.nodes;
    const idxMap = this.nodeIndexByName;
    const tuples = payload.nodeUtils;

    for (let i = 0; i < tuples.length; i++) {
      const tuple = tuples[i];
      const idx = idxMap.get(tuple[0]);
      if (idx === undefined) continue;

      const node = nodes[idx];
      node.cpuUtilPct = tuple[1];
      node.ramUtilPct = tuple[2];

      const compArr = tuple[3];
      const vramArr = tuple[4];
      const lines = node.gpuLines;
      const lineLen = lines.length;

      if (lineLen > 0) {
        let weightedCompute = 0;
        let weightedVram = 0;
        let hasIdleHoarder = false;

        for (let g = 0; g < lineLen; g++) {
          const line = lines[g];
          const comp = g < compArr.length ? compArr[g] : line.computeUtilPct;
          const vram = g < vramArr.length ? vramArr[g] : line.vramUtilPct;
          line.computeUtilPct = comp;
          line.vramUtilPct = vram;

          if (line.allocated) {
            weightedCompute += comp * line.gpuEquivalent;
            weightedVram += vram * line.gpuEquivalent;
            if (comp < 15) {
              hasIdleHoarder = true;
            }
          }
        }

        if (node.totalGpuEquivalents > 0) {
          node.avgGpuComputeUtilPct =
            Math.round((weightedCompute / node.totalGpuEquivalents) * 10) / 10;
          node.avgGpuVramUtilPct =
            Math.round((weightedVram / node.totalGpuEquivalents) * 10) / 10;
        }
        node.isIdleHoarded = hasIdleHoarder;
      }
    }

    this.emit({
      seq: payload.seq,
      timestampMs: payload.timestampMs,
      clusterConnected: payload.clusterConnected,
      activePreset: payload.activePreset,
      activeStrategy: payload.activeStrategy ?? this.state.activeStrategy,
      scoringProfile: payload.scoringProfile ?? this.state.scoringProfile,
      seedingInProgress: payload.seedingInProgress,
      seedingMessage: payload.seedingInProgress ? this.state.seedingMessage : null,
      metrics: payload.metrics,
      tickVersion: this.state.tickVersion + 1,
    });
  }

  // Toggle built-in client-side offline preview (only used when backend unreachable or standalone dev/test)
  setOfflinePreview(enabled: boolean, presetId = "default-500"): void {
    if (enabled === this.state.offlinePreview || this.state.scenarioBusy) return;

    if (enabled) {
      this.clearReconnectTimer();
      if (this.ws) {
        this.ws.onclose = null;
        this.ws.close();
        this.ws = null;
      }
      this.emit({
        offlinePreview: true,
        connectionState: "offline-preview",
        backendError: null,
        scenarioError: null,
        scenarioMessage: null,
        presets: OFFLINE_PRESETS,
        selectedWorkloadId: null,
        diagnosis: null,
        diagnosisByNode: new Map(),
      });
      const snap = generateOfflineSnapshot(presetId);
      this.applySnapshot(snap);
      this.startOfflineLoop();
    } else {
      this.stopOfflineLoop();
      this.reconnectAttempt = 0;
      this.snapshotReceived = false;
      this.nodeIndexByName.clear();
      this.emit({
        offlinePreview: false,
        connectionState: "connecting",
        backendError: null,
        activePreset: null,
        activeStrategy: "kueue",
        scoringProfile: "spread",
        strategies: OFFLINE_STRATEGIES,
        queues: [],
        scenarioError: null,
        scenarioMessage: null,
        nodes: [],
        workloads: [],
        metrics: EMPTY_METRICS,
        selectedWorkloadId: null,
        diagnosis: null,
        diagnosisByNode: new Map(),
        snapshotVersion: this.state.snapshotVersion + 1,
      });
      if (this.started) {
        void this.bootstrapRestAndWs();
      }
    }
  }

  retryLiveConnection(): void {
    if (this.state.offlinePreview) {
      this.setOfflinePreview(false);
      return;
    }
    this.reconnectAttempt = 0;
    this.emit({ connectionState: "connecting", backendError: null });
    void this.bootstrapRestAndWs();
  }

  private startOfflineLoop(): void {
    this.stopOfflineLoop();
    this.offlineTickCounter = 1;
    this.offlineTimer = window.setInterval(() => {
      if (!this.state.offlinePreview || this.state.nodes.length === 0) return;
      this.offlineTickCounter += 1;
      const tuples = stepOfflineTick(this.state.nodes, this.offlineTickCounter);
      // Apply tuples first so computeClusterMetricsFromNodes reads updated node utilizations
      const idxMap = this.nodeIndexByName;
      for (let i = 0; i < tuples.length; i++) {
        const t = tuples[i];
        const idx = idxMap.get(t[0]);
        if (idx === undefined) continue;
        const n = this.state.nodes[idx];
        n.cpuUtilPct = t[1];
        n.ramUtilPct = t[2];
        let wc = 0;
        let wv = 0;
        let hoarded = false;
        for (let g = 0; g < n.gpuLines.length; g++) {
          const gl = n.gpuLines[g];
          gl.computeUtilPct = t[3][g];
          gl.vramUtilPct = t[4][g];
          if (gl.allocated) {
            wc += gl.computeUtilPct * gl.gpuEquivalent;
            wv += gl.vramUtilPct * gl.gpuEquivalent;
            if (gl.computeUtilPct < 15) hoarded = true;
          }
        }
        if (n.totalGpuEquivalents > 0) {
          n.avgGpuComputeUtilPct = Math.round((wc / n.totalGpuEquivalents) * 10) / 10;
          n.avgGpuVramUtilPct = Math.round((wv / n.totalGpuEquivalents) * 10) / 10;
        }
        n.isIdleHoarded = hoarded;
      }
      const nextMetrics = computeClusterMetricsFromNodes(
        this.state.nodes,
        this.state.workloads
      );
      this.emit({
        seq: this.state.seq + 1,
        timestampMs: Date.now(),
        metrics: nextMetrics,
        tickVersion: this.state.tickVersion + 1,
      });
    }, 1000);
  }

  private stopOfflineLoop(): void {
    if (this.offlineTimer !== null) {
      window.clearInterval(this.offlineTimer);
      this.offlineTimer = null;
    }
  }

  async switchScenarioPreset(presetId: string, options: ScenarioApplyRequest = {}): Promise<void> {
    await this.runScenarioAction(async () => {
      const strategy = options.strategy ?? this.state.activeStrategy;
      const scoringProfile = options.scoringProfile ?? this.state.scoringProfile;
      const applying = `Applying '${presetId}' with ${STRATEGY_META[strategy].label}…`;
      this.emit({ scenarioMessage: applying });
      if (this.state.offlinePreview) {
        const snap = generateOfflineSnapshot(presetId, strategy, scoringProfile);
        this.applySnapshot({ ...snap, seq: this.state.seq + 1 });
        this.resetScenarioView();
        return "Scenario applied.";
      }

      const snapshotVersion = this.state.snapshotVersion;
      await applyScenarioPreset(presetId, { strategy, scoringProfile });
      if (this.state.snapshotVersion === snapshotVersion && this.state.scenarioMessage === applying) {
        this.emit({
          seedingInProgress: true,
          seedingMessage: applying,
          scenarioMessage: null,
        });
      }
      this.resetScenarioView();
    });
  }

  addNode(name: string, type: NodeType): Promise<boolean> {
    return this.runScenarioAction(async () => {
      const nodeName = name.trim();
      if (nodeName.length > 63 || !/^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(nodeName)) {
        throw new Error("Use up to 63 lowercase letters, numbers, and hyphens for the node name. Start and end with a letter or number.");
      }
      if (this.getNodeByName(nodeName)) throw new Error(`Node "${nodeName}" already exists.`);

      if (this.state.offlinePreview) {
        const nodes = [...this.state.nodes, createOfflineNode(nodeName, type)];
        nodes.sort((a, b) =>
          a.spine.localeCompare(b.spine) || a.rack.localeCompare(b.rack) || a.name.localeCompare(b.name)
        );
        const scheduled = reconcileOfflineGangs(nodes, this.state.workloads, this.state.scoringProfile);
        this.applyOfflineScenario(scheduled.nodes, scheduled.workloads, null);
      } else {
        const snapshotVersion = this.state.snapshotVersion;
        this.applyScenarioResponse(await createNode(nodeName, type), snapshotVersion);
      }
      this.inspectNode(nodeName, true);
      return `Added node "${nodeName}".`;
    });
  }

  evictWorkload(workloadId: string): Promise<boolean> {
    return this.runScenarioAction(async () => {
      const workload = this.state.workloads.find((entry) => entry.workloadId === workloadId);
      if (!workload) throw new Error(`Workload "${workloadId}" no longer exists.`);
      if (this.state.offlinePreview) {
        const nodes = evictOfflineWorkload(this.state.nodes, workload);
        const workloads = this.state.workloads.filter((entry) => entry !== workload);
        const scheduled = reconcileOfflineGangs(nodes, workloads, this.state.scoringProfile);
        this.applyOfflineScenario(scheduled.nodes, scheduled.workloads, this.state.activePreset);
      } else {
        const snapshotVersion = this.state.snapshotVersion;
        this.applyScenarioResponse(await deleteWorkload(workloadId), snapshotVersion);
      }
      return `Evicted workload "${workloadId}".`;
    });
  }

  removeNode(name: string): Promise<boolean> {
    return this.runScenarioAction(async () => {
      if (this.state.offlinePreview) {
        const nodes = this.state.nodes.filter((node) => node.name !== name);
        const workloads = this.state.workloads.flatMap((workload) => {
          const removed = workload.pods.filter((pod) => pod.nodeName === name);
          const running = nodes.length === 0
            ? 0
            : workload.runningPods - removed.filter((pod) => pod.phase === "Running").length;
          const pending = workload.pendingPods - removed.filter((pod) => pod.phase === "Pending").length;
          const unschedulable = workload.unschedulablePods -
            removed.filter((pod) => pod.phase === "Unschedulable").length;
          if (removed.length === 0 && running === workload.runningPods) return [workload];
          if (running + pending + unschedulable === 0) return [];
          return [{
            ...workload,
            phase: unschedulable ? "Unschedulable" as const : pending ? "Pending" as const : "Running" as const,
            totalPods: running + pending + unschedulable,
            runningPods: running,
            pendingPods: pending,
            unschedulablePods: unschedulable,
            pods: workload.pods.filter((pod) => pod.nodeName !== name),
          }];
        });
        this.applyOfflineScenario(nodes, workloads, null);
      } else {
        const snapshotVersion = this.state.snapshotVersion;
        this.applyScenarioResponse(await deleteNode(name), snapshotVersion);
      }
      return `Removed node "${name}".`;
    });
  }

  saveScenario(): Promise<boolean> {
    return this.runScenarioAction(async () => {
      const scenario = this.state.offlinePreview
        ? {
            version: 1,
            mode: "offline",
            activePreset: this.state.activePreset,
            activeStrategy: this.state.activeStrategy,
            scoringProfile: this.state.scoringProfile,
            nodes: this.state.nodes,
            workloads: this.state.workloads,
          }
        : await exportScenario();
      downloadScenario(scenario);
      return "Scenario saved.";
    });
  }

  loadScenario(file: File): Promise<boolean> {
    return this.runScenarioAction(async () => {
      const data = readScenarioFile(await file.text(), this.state.offlinePreview ? "offline" : "live");
      if (this.state.offlinePreview) {
        if (!isOfflineScenario(data)) throw new Error("This file contains invalid Offline Preview scenario data.");
        const strategy = data.activeStrategy ?? "kueue";
        this.applyOfflineScenario(
          data.nodes,
          data.workloads.map((workload) => workload.controllerKind && workload.schedulerStrategy
            && workload.queueName !== undefined && workload.admissionStatus !== undefined
            ? { ...workload, controllerKind: workload.controllerKind, schedulerStrategy: workload.schedulerStrategy, queueName: workload.queueName, admissionStatus: workload.admissionStatus }
            : describeOfflineWorkload(workload, strategy)),
          data.activePreset,
          strategy,
          data.scoringProfile ?? "spread"
        );
      } else {
        const snapshotVersion = this.state.snapshotVersion;
        this.applyScenarioResponse(await importScenario(data), snapshotVersion);
      }
      this.resetScenarioView();
      return "Scenario loaded.";
    });
  }

  private async runScenarioAction(action: () => Promise<string | void>): Promise<boolean> {
    if (
      this.state.scenarioBusy || this.state.seedingInProgress ||
      (!this.state.offlinePreview && this.state.connectionState !== "live")
    ) return false;

    this.emit({ scenarioBusy: true, scenarioError: null, scenarioMessage: null });
    try {
      const message = await action();
      if (message) this.emit({ scenarioMessage: message });
      return true;
    } catch (err) {
      this.emit({ scenarioError: err instanceof Error ? err.message : "Scenario action failed." });
      return false;
    } finally {
      this.emit({ scenarioBusy: false });
    }
  }

  private applyScenarioResponse(snapshot: ClusterSnapshot, snapshotVersion: number): void {
    if (this.state.snapshotVersion === snapshotVersion || snapshot.seq >= this.state.seq) {
      this.applySnapshot(snapshot);
    }
  }

  private applyOfflineScenario(
    nodes: ClusterSnapshot["nodes"],
    workloads: ClusterSnapshot["workloads"],
    activePreset: string | null,
    activeStrategy = this.state.activeStrategy,
    scoringProfile = this.state.scoringProfile
  ): void {
    this.applySnapshot({
      seq: this.state.seq + 1,
      timestampMs: Date.now(),
      clusterConnected: false,
      activePreset,
      activeStrategy,
      scoringProfile,
      strategies: OFFLINE_STRATEGIES,
      seedingInProgress: false,
      metrics: computeClusterMetricsFromNodes(nodes, workloads),
      nodes,
      workloads,
      queues: summarizeOfflineQueues(nodes, workloads, activeStrategy),
    });
  }

  private resetScenarioView(): void {
    this.inspectNode(null);
    this.openYaml(null);
    this.resetFilters();
    void this.selectWorkloadForXRay(null);
  }

  setCanvasColorMode(mode: CanvasColorMode): void {
    this.emit({
      canvasColorMode: mode,
      priorColorMode: mode !== "xray" ? mode : this.state.priorColorMode,
    });
  }

  updateFilters(patch: Partial<NodeFilterState>): void {
    this.emit({
      filters: { ...this.state.filters, ...patch },
    });
  }

  resetFilters(): void {
    this.emit({
      filters: { ...DEFAULT_FILTERS },
    });
  }

  focusSpineOrRack(spine: string | null, rack: string | null): void {
    this.emit({
      filters: {
        ...this.state.filters,
        spine,
        rack,
      },
    });
  }

  setActiveView(view: ActiveView): void {
    this.emit({ activeView: view });
  }

  openYaml(target: YamlTarget | null): void {
    this.emit({ yamlTarget: target });
  }

  // Jump to the Workloads view and expand/scroll to one workload.
  focusWorkload(workloadId: string): void {
    this.emit({
      activeView: "workloads",
      focusedWorkloadId: workloadId,
      focusRequestSeq: this.state.focusRequestSeq + 1,
    });
  }

  inspectNode(nodeName: string | null, scrollGrid = false): void {
    if (!nodeName) {
      this.emit({ inspectedNodeName: null });
      return;
    }
    const patch: Partial<ClusterStoreState> = {
      inspectedNodeName: nodeName,
    };
    if (scrollGrid) {
      patch.scrollTargetNodeName = nodeName;
      patch.scrollRequestSeq = this.state.scrollRequestSeq + 1;
    }
    this.emit(patch);
  }

  async selectWorkloadForXRay(workloadId: string | null, silentRefresh = false): Promise<void> {
    if (this.diagnosisAbort) {
      this.diagnosisAbort.abort();
      this.diagnosisAbort = null;
    }

    if (!workloadId || (!silentRefresh && this.state.selectedWorkloadId === workloadId)) {
      // Toggle off X-Ray
      this.emit({
        selectedWorkloadId: null,
        diagnosisLoading: false,
        diagnosisError: null,
        diagnosis: null,
        diagnosisByNode: new Map(),
        canvasColorMode:
          this.state.canvasColorMode === "xray"
            ? this.state.priorColorMode
            : this.state.canvasColorMode,
        filters: {
          ...this.state.filters,
          xrayCode: null,
          quickFilter:
            this.state.filters.quickFilter === "xray-fit" ||
            this.state.filters.quickFilter === "xray-nearmiss"
              ? "all"
              : this.state.filters.quickFilter,
        },
      });
      return;
    }

    const rememberMode =
      this.state.canvasColorMode !== "xray"
        ? this.state.canvasColorMode
        : this.state.priorColorMode;

    if (!silentRefresh) {
      this.emit({
        selectedWorkloadId: workloadId,
        diagnosisLoading: true,
        diagnosisError: null,
        priorColorMode: rememberMode,
        canvasColorMode: "xray",
        filters: { ...this.state.filters, xrayCode: null },
      });
    }

    if (this.state.offlinePreview) {
      const wl = this.state.workloads.find((w) => w.workloadId === workloadId);
      if (!wl) {
        this.emit({
          diagnosisLoading: false,
          diagnosisError: `Workload ${workloadId} not found`,
        });
        return;
      }
      const diag = evaluateOfflineWorkloadDiagnosis(this.state.nodes, wl);
      const byNode = new Map<string, NodeFitEvaluation>();
      for (let i = 0; i < diag.nodeEvaluations.length; i++) {
        const ev = diag.nodeEvaluations[i];
        byNode.set(ev.nodeName, ev);
      }
      this.emit({
        diagnosisLoading: false,
        diagnosis: diag,
        diagnosisByNode: byNode,
      });
      return;
    }

    const controller = new AbortController();
    this.diagnosisAbort = controller;

    try {
      const diag = await fetchWorkloadDiagnosis(workloadId, controller.signal);
      if (controller.signal.aborted) return;
      const byNode = new Map<string, NodeFitEvaluation>();
      for (let i = 0; i < diag.nodeEvaluations.length; i++) {
        const ev = diag.nodeEvaluations[i];
        byNode.set(ev.nodeName, ev);
      }
      this.emit({
        diagnosisLoading: false,
        diagnosisError: null,
        diagnosis: diag,
        diagnosisByNode: byNode,
      });
    } catch (err) {
      if (controller.signal.aborted) return;
      this.emit({
        diagnosisLoading: false,
        diagnosisError:
          err instanceof Error ? err.message : "Failed to diagnose workload",
      });
    }
  }

  filterByXRayCode(code: NodeFitCode | null): void {
    this.emit({
      filters: {
        ...this.state.filters,
        xrayCode: this.state.filters.xrayCode === code ? null : code,
      },
    });
  }
}

export const clusterStore = new ClusterStore();

export function useClusterStore<T>(selector: (state: ClusterStoreState) => T): T {
  return useSyncExternalStore(
    clusterStore.subscribe,
    () => selector(clusterStore.getState()),
    () => selector(clusterStore.getState())
  );
}
