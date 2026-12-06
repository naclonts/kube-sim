import { Plus } from "lucide-react";
import { useId, useState } from "react";
import { clusterStore, useClusterStore } from "../store/clusterStore";
import { NODE_TYPES, type NodeType } from "../types/cluster";

const fieldClass =
  "rounded-md border border-slate-700 bg-panel-950 px-2 py-1 font-mono text-xs text-slate-200 focus:border-cyan-500/60 focus:outline-none disabled:opacity-50";

export function AddNodeForm() {
  const [name, setName] = useState("");
  const [type, setType] = useState<NodeType>("cpu-standard");
  const connectionState = useClusterStore((s) => s.connectionState);
  const scenarioBusy = useClusterStore((s) => s.scenarioBusy);
  const seedingInProgress = useClusterStore((s) => s.seedingInProgress);
  const nameId = useId();
  const typeId = useId();

  if (connectionState !== "live" && connectionState !== "offline-preview") return null;

  const disabled = scenarioBusy || seedingInProgress;

  return (
    <form
      className="flex shrink-0 flex-wrap items-center gap-2.5 border-b border-slate-800 bg-panel-900/90 px-3.5 py-2"
      onSubmit={async (event) => {
        event.preventDefault();
        if (await clusterStore.addNode(name, type)) setName("");
      }}
    >
      <div className="flex items-center gap-1.5">
        <label htmlFor={nameId} className="font-mono text-[11px] text-slate-400">
          Node name
        </label>
        <input
          className={`${fieldClass} w-32`}
          id={nameId}
          value={name}
          placeholder="worker-1"
          autoComplete="off"
          spellCheck={false}
          maxLength={63}
          required
          disabled={disabled}
          onChange={(event) => setName(event.target.value)}
        />
      </div>
      <div className="flex items-center gap-1.5">
        <label htmlFor={typeId} className="font-mono text-[11px] text-slate-400">
          Node type
        </label>
        <select
          className={fieldClass}
          id={typeId}
          value={type}
          disabled={disabled}
          onChange={(event) => setType(event.target.value as NodeType)}
        >
          {Object.entries(NODE_TYPES).map(([id, label]) => (
            <option key={id} value={id}>{label}</option>
          ))}
        </select>
      </div>
      <button
        type="submit"
        disabled={disabled || !name.trim()}
        className="inline-flex items-center gap-1 rounded-md border border-cyan-500/40 bg-cyan-500/15 px-2.5 py-1 font-mono text-xs text-cyan-200 hover:bg-cyan-500/25 disabled:cursor-not-allowed disabled:opacity-50"
      >
        <Plus className="h-3.5 w-3.5" aria-hidden="true" />
        Add node
      </button>
    </form>
  );
}
