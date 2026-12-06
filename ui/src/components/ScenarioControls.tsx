import { Download, Loader2, Upload } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { clusterStore, useClusterStore } from "../store/clusterStore";

const actionClass =
  "inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-panel-950 px-2.5 py-1 font-mono text-[11px] text-slate-200 hover:border-cyan-500/60 hover:text-cyan-200 disabled:cursor-not-allowed disabled:opacity-50";

export function ScenarioControls() {
  const presets = useClusterStore((s) => s.presets);
  const activePreset = useClusterStore((s) => s.activePreset);
  const connectionState = useClusterStore((s) => s.connectionState);
  const scenarioBusy = useClusterStore((s) => s.scenarioBusy);
  const seedingInProgress = useClusterStore((s) => s.seedingInProgress);
  const scenarioMessage = useClusterStore((s) => s.scenarioMessage);
  const scenarioError = useClusterStore((s) => s.scenarioError);
  const [chosenPreset, setChosenPreset] = useState<string | null>(null);
  const selectId = useId();
  const uploadRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    setChosenPreset(null);
  }, [activePreset, connectionState]);

  const selectedPreset = presets.find((preset) => preset.presetId === (chosenPreset ?? activePreset));
  const available = connectionState === "live" || connectionState === "offline-preview";
  const disabled = !available || scenarioBusy || seedingInProgress;

  return (
    <div className="flex flex-wrap items-center gap-2">
      <form
        className="flex max-w-full flex-wrap items-center gap-1.5"
        onSubmit={(event) => {
          event.preventDefault();
          if (selectedPreset) void clusterStore.switchScenarioPreset(selectedPreset.presetId);
        }}
      >
        <label htmlFor={selectId} className="font-mono text-[10px] uppercase tracking-wider text-slate-400">
          Scenario preset
        </label>
        <select
          id={selectId}
          value={selectedPreset?.presetId ?? ""}
          title={selectedPreset?.description}
          onChange={(event) => setChosenPreset(event.target.value)}
          disabled={disabled}
          className="max-w-[12rem] rounded-md border border-slate-700 bg-panel-950 px-2 py-1 font-mono text-[11px] text-slate-200 focus:border-cyan-500/60 focus:outline-none disabled:opacity-50"
        >
          <option value="" disabled>{available ? "Custom scenario" : "Choose a preset"}</option>
          {presets.map((preset) => (
            <option key={preset.presetId} value={preset.presetId}>
              {preset.nodeCount === 0 ? `${preset.title} (0 nodes)` : preset.title}
            </option>
          ))}
        </select>
        <button
          type="submit"
          aria-label="Apply preset"
          disabled={disabled || !selectedPreset}
          className={actionClass}
        >
          Apply
        </button>
      </form>

      <button
        type="button"
        aria-label="Save scenario"
        disabled={disabled}
        onClick={() => void clusterStore.saveScenario()}
        className={actionClass}
      >
        <Download className="h-3.5 w-3.5" aria-hidden="true" />
        Save
      </button>
      <button
        type="button"
        aria-label="Load scenario"
        disabled={disabled}
        onClick={() => uploadRef.current?.click()}
        className={actionClass}
      >
        <Upload className="h-3.5 w-3.5" aria-hidden="true" />
        Load
      </button>
      <input
        ref={uploadRef}
        type="file"
        accept=".json,application/json"
        aria-label="Scenario JSON file"
        hidden
        onChange={async (event) => {
          const file = event.currentTarget.files?.[0];
          event.currentTarget.value = "";
          if (file && await clusterStore.loadScenario(file)) setChosenPreset(null);
        }}
      />

      {scenarioBusy && (
        <span role="status" className="inline-flex items-center gap-1.5 font-mono text-[11px] text-cyan-300">
          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
          Working…
        </span>
      )}
      {scenarioError ? (
        <span role="alert" className="max-w-sm text-[11px] text-rose-300">
          {scenarioError}
        </span>
      ) : scenarioMessage && (
        <span role="status" className="max-w-sm text-[11px] text-slate-300">
          {scenarioMessage}
        </span>
      )}
    </div>
  );
}
