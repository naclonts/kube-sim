import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { NodeGrid } from "../components/NodeGrid";
import { NodeInspectorDrawer } from "../components/NodeInspectorDrawer";
import { AddWorkload } from "../components/AddWorkload";
import { ScenarioControls } from "../components/ScenarioControls";
import { WorkloadsPanel } from "../components/WorkloadsPanel";
import { generateOfflineSnapshot } from "../mock/offlineSimulator";
import { clusterStore } from "../store/clusterStore";

function readFile(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(blob);
  });
}

it("builds a small scenario from empty and restores it from the saved JSON file", async () => {
  const download = vi.fn((_blob: Blob) => "blob:scenario");
  vi.stubGlobal("URL", class extends URL {
    static override createObjectURL = download;
    static override revokeObjectURL = vi.fn();
  });
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});

  act(() => clusterStore.setOfflinePreview(true));
  const { unmount } = render(
    <>
      <ScenarioControls />
      <NodeGrid />
      <NodeInspectorDrawer />
    </>
  );

  try {
    fireEvent.change(screen.getByLabelText("Scenario preset"), { target: { value: "empty" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply preset" }));
    await screen.findByText("No nodes in this scenario");
    expect(clusterStore.getState().workloads).toEqual([]);

    fireEvent.change(screen.getByLabelText("Node name"), { target: { value: "worker-1" } });
    fireEvent.change(screen.getByLabelText("Node type"), { target: { value: "h100-whole" } });
    fireEvent.click(screen.getByRole("button", { name: "Add node" }));
    await screen.findByText('Added node "worker-1".');
    expect(clusterStore.getNodeByName("worker-1")?.freeWholeGpus).toBe(8);

    fireEvent.click(screen.getByRole("button", { name: "Save scenario" }));
    await screen.findByText("Scenario saved.");
    expect(download).toHaveBeenCalledOnce();
    const data = download.mock.calls[0][0];
    const file = new File([data], "scenario.json", { type: "application/json" });
    Object.defineProperty(file, "text", { value: () => readFile(file) });

    fireEvent.click(screen.getByRole("button", { name: "Remove node" }));
    await screen.findByText('Removed node "worker-1".');
    expect(clusterStore.getState().nodes).toEqual([]);

    fireEvent.change(screen.getByLabelText("Scenario JSON file"), { target: { files: [file] } });
    await screen.findByText("Scenario loaded.");
    expect(clusterStore.getNodeByName("worker-1")?.freeWholeGpus).toBe(8);

    const invalid = { text: async () => "{" };
    fireEvent.change(screen.getByLabelText("Scenario JSON file"), { target: { files: [invalid] } });
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Choose a valid scenario JSON file."));
    expect(clusterStore.getNodeByName("worker-1")?.freeWholeGpus).toBe(8);
  } finally {
    unmount();
    act(() => clusterStore.setOfflinePreview(false));
    click.mockRestore();
    vi.unstubAllGlobals();
  }
});

it("switches offline strategy and scoring, then evicts a partial raw gang", async () => {
  act(() => clusterStore.setOfflinePreview(true));
  const { unmount } = render(<><ScenarioControls /><WorkloadsPanel /></>);
  try {
    expect(screen.getByText("Kueue Queues · gpu-fleet")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Strategy"), { target: { value: "raw" } });
    fireEvent.change(screen.getByLabelText("Scoring"), { target: { value: "binpack" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply preset" }));
    await screen.findByText("Scenario applied.");
    expect(clusterStore.getState().scoringProfile).toBe("binpack");
    expect(screen.queryByText("Kueue Queues · gpu-fleet")).not.toBeInTheDocument();

    const card = screen.getByTestId("workload-card-wl-rlhf-rack-locked-02");
    expect(within(card).getByText("Partial Deadlock (2/6 Running)")).toBeInTheDocument();
    fireEvent.click(within(card).getByRole("button", { name: "Evict Workload wl-rlhf-rack-locked-02" }));
    await screen.findByText('Evicted workload "wl-rlhf-rack-locked-02".');
    expect(screen.queryByTestId("workload-card-wl-rlhf-rack-locked-02")).not.toBeInTheDocument();
    expect(clusterStore.getState().selectedWorkloadId).toBeNull();
  } finally {
    unmount();
    act(() => clusterStore.setOfflinePreview(false));
  }
});

it("preserves edited workload YAML across tabs and submits the selected draft", async () => {
  const snapshot = generateOfflineSnapshot("empty");
  act(() => clusterStore.applySnapshot({ ...snapshot, clusterConnected: true }));
  const generated = "apiVersion: batch/v1\nkind: Job\n";
  const edited = generated + "# edited\n";
  const fetchMock = vi.fn()
    .mockResolvedValueOnce({ ok: true, json: async () => ({ yaml: generated, form: null }) })
    .mockResolvedValueOnce({ ok: true, json: async () => ({ yaml: generated, form: null }) })
    .mockResolvedValueOnce({ ok: true, json: async () => ({ workloadId: "smoke" }) });
  vi.stubGlobal("fetch", fetchMock);
  const { unmount } = render(<AddWorkload />);
  try {
    fireEvent.click(screen.getByRole("button", { name: "Add Workload" }));
    fireEvent.change(screen.getByLabelText("Name"), { target: { value: "smoke" } });
    fireEvent.click(screen.getByRole("button", { name: "YAML" }));
    const draft = screen.getByLabelText("Workload YAML");
    await waitFor(() => expect(draft).toHaveValue(generated));
    fireEvent.change(draft, { target: { value: edited } });
    fireEvent.click(screen.getByRole("button", { name: "Form" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "YAML" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "YAML" }));
    expect(screen.getByLabelText("Workload YAML")).toHaveValue(edited);
    fireEvent.click(screen.getByRole("button", { name: "Create workload" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(fetchMock).toHaveBeenLastCalledWith("/api/workloads", expect.objectContaining({
      body: JSON.stringify({ yaml: edited }),
    }));
  } finally {
    unmount();
    vi.unstubAllGlobals();
  }
});
