import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NodeInspectorDrawer } from "../components/NodeInspectorDrawer";
import { WorkloadsFocusView } from "../components/WorkloadsFocusView";
import { YamlInspectorDrawer } from "../components/YamlInspectorDrawer";
import { generateOfflineSnapshot } from "../mock/offlineSimulator";
import { clusterStore } from "../store/clusterStore";
import type { WorkloadItem } from "../types/cluster";

// JSDOM has no layout, so the real virtualizer renders nothing; render every row instead.
vi.mock("@tanstack/react-virtual", () => ({
  useVirtualizer: ({ count }: { count: number }) => ({
    getTotalSize: () => count * 112,
    getVirtualItems: () =>
      Array.from({ length: count }, (_, i) => ({ index: i, start: i * 112, key: i })),
    measureElement: () => undefined,
    scrollToIndex: () => undefined,
  }),
}));

afterEach(() => {
  act(() => {
    clusterStore.openYaml(null);
    clusterStore.inspectNode(null);
    clusterStore.setActiveView("nodes");
    clusterStore.setOfflinePreview(false);
    clusterStore.stop();
  });
});

describe("Workloads focus view & YAML inspector", () => {
  it("lists all workloads with desired vs running, expands pods, and opens workload/pod YAML", () => {
    act(() => {
      clusterStore.setOfflinePreview(true, "default-500");
      clusterStore.setActiveView("workloads");
    });
    const { workloads } = clusterStore.getState();
    const target = workloads.find((w) => w.pods.length > 0 && w.phase !== "Running") ?? workloads[0];

    render(
      <div>
        <WorkloadsFocusView />
        <YamlInspectorDrawer />
      </div>
    );

    // All tab shows every workload
    expect(screen.getByText(`All (${workloads.length})`)).toBeInTheDocument();

    const row = screen.getByTestId(`workload-row-${target.workloadId}`);
    expect(row).toHaveTextContent(`/ ${target.totalPods}`);

    // Expand pods -> per-pod YAML buttons
    fireEvent.click(row.querySelector('button[aria-label="Expand pods"]') as HTMLElement);
    expect(row).toHaveTextContent(target.pods[0].name);

    // Workload YAML
    const yamlButtons = Array.from(row.querySelectorAll("button")).filter((b) =>
      b.textContent?.includes("YAML")
    );
    act(() => {
      fireEvent.click(yamlButtons[0]);
    });
    expect(clusterStore.getState().yamlTarget).toEqual({ kind: "workload", name: target.workloadId });
    const dialog = screen.getByRole("dialog", { name: `YAML Inspector: ${target.workloadId}` });
    expect(within(dialog).getByText("v1/Pod[]")).toBeInTheDocument();
    expect(within(dialog).queryByText(/kube-sim\.io\/v1alpha1/)).not.toBeInTheDocument();
    expect(within(dialog).queryByText("spec.gangScheduling")).not.toBeInTheDocument();
    expect(screen.getAllByText("kind").length).toBeGreaterThan(0);

    // Pod YAML (last button in the first pod row)
    act(() => {
      clusterStore.openYaml({ kind: "pod", name: target.pods[0].name });
    });
    expect(screen.getByText("v1/Pod")).toBeInTheDocument();

    // Escape-equivalent close
    act(() => {
      clusterStore.openYaml(null);
    });
    expect(screen.queryByText("v1/Pod")).not.toBeInTheDocument();
  });

  it("node inspector lists CPU-only pods and offers YAML + View in Workloads", () => {
    const snap = generateOfflineSnapshot("default-500");
    const node = snap.nodes[0];
    const base = snap.workloads[0];
    const cpuOnly: WorkloadItem = {
      ...base,
      workloadId: "wl-cpu-only",
      workloadType: "cpu-etl",
      phase: "Running",
      failureCategory: "NONE",
      perPodGpuRequest: 0,
      totalPods: 1,
      runningPods: 1,
      pendingPods: 0,
      unschedulablePods: 0,
      pods: [{ name: "wl-cpu-only-0", phase: "Running", nodeName: node.name, schedulerMessage: null }],
    };
    act(() => {
      clusterStore.applySnapshot({ ...snap, workloads: [...snap.workloads, cpuOnly] });
      clusterStore.inspectNode(node.name);
    });

    render(<NodeInspectorDrawer />);
    const podRow = screen.getByTestId("node-pod-wl-cpu-only-0");
    expect(podRow).toHaveTextContent("CPU only");

    fireEvent.click(screen.getByLabelText("View Node YAML"));
    expect(clusterStore.getState().yamlTarget).toEqual({ kind: "node", name: node.name });

    fireEvent.click(within(podRow).getByText("View in Workloads"));
    expect(clusterStore.getState().activeView).toBe("workloads");
    expect(clusterStore.getState().focusedWorkloadId).toBe("wl-cpu-only");
  });
});
