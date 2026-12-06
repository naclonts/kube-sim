import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { KpiRibbon } from "../components/KpiRibbon";
import { NodeCard } from "../components/NodeCard";
import { WorkloadsPanel } from "../components/WorkloadsPanel";
import {
  createOfflineNode,
  evaluateOfflineWorkloadDiagnosis,
  generateOfflineSnapshot,
  stepOfflineTick,
} from "../mock/offlineSimulator";
import { ClusterStore, clusterStore } from "../store/clusterStore";
import type { NodeSnapshot } from "../types/cluster";

describe("kube-sim High-Scale Cluster Store & UI Components", () => {
  it("applies 5,000-node 1Hz delta ticks in O(N) accurately", () => {
    const store = new ClusterStore();
    const snap = generateOfflineSnapshot("stress-5000");
    expect(snap.nodes.length).toBe(5000);

    store.applySnapshot(snap);
    expect(store.getState().nodes.length).toBe(5000);

    const tuples = stepOfflineTick(store.getState().nodes, 5);
    const t0 = performance.now();
    store.applyTick({
      seq: 2,
      timestampMs: Date.now(),
      clusterConnected: true,
      activePreset: "stress-5000",
      activeStrategy: snap.activeStrategy,
      scoringProfile: snap.scoringProfile,
      seedingInProgress: false,
      metrics: snap.metrics,
      nodeUtils: tuples,
    });
    const elapsedMs = performance.now() - t0;

    expect(store.getState().seq).toBe(2);
    expect(store.getState().tickVersion).toBe(2);
    // 5,000 nodes update well under 50ms even in CI/JSDOM
    expect(elapsedMs).toBeLessThan(80);
  });

  it("renders crisp GPU, NVLink, CPU, and Host RAM lines on NodeCard including stranding warning", () => {
    const strandedNode: NodeSnapshot = {
      name: "kwok-l40s-0042",
      spine: "spine-01",
      rack: "rack-s01-r02",
      zone: "us-sim-1a",
      nodePool: "l40s-whole",
      networkTier: "roce-400g",
      gpuProduct: "NVIDIA-L40S-48GB",
      gpuMode: "whole",
      migStrategy: "none",
      physicalGpuCount: 4,
      nvlinkDomainSize: 2,
      hourlyCostUsd: 7.6,
      ready: true,
      cpuCapacityCores: 64,
      cpuAllocatedCores: 62,
      cpuUtilPct: 94,
      ramCapacityMiB: 256 * 1024,
      ramAllocatedMiB: 244 * 1024,
      ramUtilPct: 90,
      gpuLines: [
        {
          lineId: "gpu-0",
          physicalGpuIndex: 0,
          nvlinkDomainId: 0,
          profile: "whole",
          gpuEquivalent: 1,
          vramCapacityMiB: 49152,
          allocated: true,
          podName: "wl-vllm-0-0",
          workloadId: "wl-vllm-0",
          workloadType: "inference-realtime",
          utilProfile: "compute-bound",
          computeUtilPct: 89,
          vramAllocatedMiB: 49152,
          vramUtilPct: 84,
        },
        {
          lineId: "gpu-1",
          physicalGpuIndex: 1,
          nvlinkDomainId: 0,
          profile: "whole",
          gpuEquivalent: 1,
          vramCapacityMiB: 49152,
          allocated: true,
          podName: "wl-hoard-nb-0",
          workloadId: "wl-hoard-nb",
          workloadType: "notebook-interactive",
          utilProfile: "idle-hoarder",
          computeUtilPct: 3,
          vramAllocatedMiB: 49152,
          vramUtilPct: 18,
        },
        {
          lineId: "gpu-2",
          physicalGpuIndex: 2,
          nvlinkDomainId: 1,
          profile: "whole",
          gpuEquivalent: 1,
          vramCapacityMiB: 49152,
          allocated: false,
          podName: null,
          workloadId: null,
          workloadType: null,
          utilProfile: null,
          computeUtilPct: 0,
          vramAllocatedMiB: 0,
          vramUtilPct: 0,
        },
        {
          lineId: "gpu-3",
          physicalGpuIndex: 3,
          nvlinkDomainId: 1,
          profile: "whole",
          gpuEquivalent: 1,
          vramCapacityMiB: 49152,
          allocated: false,
          podName: null,
          workloadId: null,
          workloadType: null,
          utilProfile: null,
          computeUtilPct: 0,
          vramAllocatedMiB: 0,
          vramUtilPct: 0,
        },
      ],
      totalGpuEquivalents: 4,
      allocatedGpuEquivalents: 2,
      freeGpuEquivalents: 2,
      freeWholeGpus: 2,
      avgGpuComputeUtilPct: 46,
      avgGpuVramUtilPct: 51,
      isFragmented: false,
      isStrandedByCpuOrRam: true,
      isIdleHoarded: true,
      podCount: 3,
    };

    const onSelect = vi.fn();
    render(
      <NodeCard
        node={strandedNode}
        isInspected={false}
        xrayEvaluation={{
          nodeName: strandedNode.name,
          spine: strandedNode.spine,
          rack: strandedNode.rack,
          fit: false,
          code: "STRANDED_BY_CPU",
          detail: "2 free GPUs stranded: only 2c free vCPU (pod needs 24c).",
        }}
        onSelect={onSelect}
      />
    );

    expect(screen.getByText("kwok-l40s-0042")).toBeInTheDocument();
    expect(screen.getByText("L40S-48GB")).toBeInTheDocument();
    expect(screen.getByText("NVLink ×2")).toBeInTheDocument();
    expect(screen.getByText("NVL0")).toBeInTheDocument();
    expect(screen.getByText("NVL1")).toBeInTheDocument();
    expect(screen.getByText("GPU 0")).toBeInTheDocument();
    expect(screen.getByText("GPU 3")).toBeInTheDocument();
    expect(screen.getByText("wl-vllm-0")).toBeInTheDocument();
    expect(screen.getByText("62/64c alloc")).toBeInTheDocument();
    expect(screen.getByText("244G/256G alloc")).toBeInTheDocument();
    expect(
      screen.getByText(/2 free GPUs stranded: only 2c free vCPU/i)
    ).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("node-card-kwok-l40s-0042"));
    expect(onSelect).toHaveBeenCalledWith("kwok-l40s-0042");
  });

  it("labels a GPU taint rejection in offline X-Ray for a CPU workload", () => {
    const cpu = createOfflineNode("cpu-worker", "cpu-standard");
    const gpu = createOfflineNode("gpu-worker", "h100-whole");
    const workload = {
      ...generateOfflineSnapshot("default-500").workloads[0],
      gpuResourceName: "none",
      perPodGpuRequest: 0,
      perPodCpuCores: 2,
      perPodRamMiB: 4096,
      targetGpuSku: null,
      requiredSpine: null,
    };
    const diagnosis = evaluateOfflineWorkloadDiagnosis([cpu, gpu], workload);
    const [cpuEval, gpuEval] = diagnosis.nodeEvaluations;
    expect(cpuEval.fit).toBe(true);
    expect(gpuEval.code).toBe("UNTOLERATED_TAINT");
    expect(diagnosis.rejectedByCode).toEqual({ UNTOLERATED_TAINT: 1 });

    render(<NodeCard node={gpu} isInspected={false} xrayEvaluation={gpuEval} onSelect={vi.fn()} />);
    expect(screen.getByText("Untolerated Taint")).toBeInTheDocument();
    expect(screen.getByText("REJECTED")).toBeInTheDocument();
    expect(screen.getByText(/nvidia.com\/gpu=present:NoSchedule/)).toBeInTheDocument();
  });

  it("renders KPI Ribbon & activates X-Ray mode when clicking an Unschedulable workload", () => {
    act(() => {
      clusterStore.setOfflinePreview(true, "default-500");
    });

    const { unmount } = render(
      <div>
        <KpiRibbon />
        <WorkloadsPanel />
      </div>
    );

    expect(screen.getByText(/GPU Alloc vs. Real Util/i)).toBeInTheDocument();
    expect(screen.getByText(/\$\/GPU-hr Efficiency/i)).toBeInTheDocument();

    const targetWlCard = screen.getByTestId(
      "workload-card-wl-train-llama3-405b-01"
    );
    act(() => {
      fireEvent.click(targetWlCard);
    });

    expect(clusterStore.getState().selectedWorkloadId).toBe(
      "wl-train-llama3-405b-01"
    );
    expect(clusterStore.getState().canvasColorMode).toBe("xray");
    expect(clusterStore.getState().diagnosisByNode.size).toBe(500);

    unmount();
    act(() => {
      clusterStore.setOfflinePreview(false);
      clusterStore.stop();
    });
  });
});
