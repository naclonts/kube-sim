import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { NodeGrid } from "../components/NodeGrid";
import { NodeInspectorDrawer } from "../components/NodeInspectorDrawer";
import { ScenarioControls } from "../components/ScenarioControls";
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
