import { useEffect } from "react";
import { KpiRibbon } from "./components/KpiRibbon";
import { NodeGrid } from "./components/NodeGrid";
import { NodeInspectorDrawer } from "./components/NodeInspectorDrawer";
import { TopHeaderBar } from "./components/TopHeaderBar";
import { TopologyCanvas } from "./components/TopologyCanvas";
import { WorkloadsPanel } from "./components/WorkloadsPanel";
import { WorkloadsFocusView } from "./components/WorkloadsFocusView";
import { YamlInspectorDrawer } from "./components/YamlInspectorDrawer";
import { clusterStore, useClusterStore } from "./store/clusterStore";

export function App() {
  const activeView = useClusterStore((s) => s.activeView);
  useEffect(() => {
    clusterStore.start();
    return () => {
      clusterStore.stop();
    };
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        const st = clusterStore.getState();
        if (st.yamlTarget) {
          clusterStore.openYaml(null);
        } else if (st.inspectedNodeName) {
          clusterStore.inspectNode(null);
        } else if (st.selectedWorkloadId) {
          void clusterStore.selectWorkloadForXRay(null);
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  return (
    <div className="h-screen w-screen overflow-hidden flex flex-col bg-panel-950 text-slate-100">
      <TopHeaderBar />
      <KpiRibbon />

      <main className="flex-1 min-h-0 flex flex-col lg:flex-row overflow-hidden">
        {activeView === "workloads" ? (
          <WorkloadsFocusView />
        ) : (
          <>
            {/* Left/Center: Tier 1 Topology Canvas + Tier 2 Virtualized Node Grid */}
            <div className="flex-1 min-w-0 min-h-0 flex flex-col overflow-hidden">
              <TopologyCanvas />
              <NodeGrid />
            </div>

            {/* Right: Blocked / Pending / Running Workloads Queue + X-Ray Diagnostics */}
            <WorkloadsPanel />
          </>
        )}
      </main>

      {/* Slide-over Node Detail Inspector */}
      <NodeInspectorDrawer />

      {/* K8s YAML Inspector (above everything) */}
      <YamlInspectorDrawer />
    </div>
  );
}

export default App;
