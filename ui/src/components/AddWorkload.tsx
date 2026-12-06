import { Plus, X } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { createWorkload, previewWorkload } from "../api/client";
import { clusterStore, useClusterStore } from "../store/clusterStore";
import { WORKLOAD_GPU_RESOURCES, type WorkloadForm } from "../types/cluster";

const fieldClass = "w-full rounded-md border border-slate-700 bg-panel-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 focus:border-cyan-400 focus:outline-none disabled:opacity-50";
const actionClass = "inline-flex items-center gap-1.5 rounded-md border border-slate-700 px-2.5 py-1.5 font-mono text-xs text-slate-200 hover:border-cyan-500/60 hover:text-cyan-200 disabled:cursor-not-allowed disabled:opacity-50";

export function AddWorkload() {
  const canAdd = useClusterStore((state) =>
    state.connectionState === "live" && state.clusterConnected &&
    !state.scenarioBusy && !state.seedingInProgress);
  const [open, setOpen] = useState(false);

  return (
    <>
      <button
        type="button"
        className={actionClass}
        disabled={!canAdd}
        title={canAdd ? undefined : "Available on a connected KWOK cluster while idle"}
        onClick={() => setOpen(true)}
      >
        <Plus className="h-3.5 w-3.5" aria-hidden="true" /> Add Workload
      </button>
      {open && <WorkloadDialog onDismiss={() => setOpen(false)} />}
    </>
  );
}

function WorkloadDialog({ onDismiss }: { onDismiss: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const headingId = useId();
  const strategy = useClusterStore((state) => state.activeStrategy);
  const [form, setForm] = useState<WorkloadForm>(() => ({
    kind: "Job",
    name: `workload-${Date.now().toString(36)}`,
    replicas: 1,
    gpuResource: "nvidia.com/gpu",
    gpusPerReplica: 1,
  }));
  const [tab, setTab] = useState<"Form" | "YAML">("Form");
  const [draft, setDraft] = useState("");
  const [draftDirty, setDraftDirty] = useState(false);
  const [draftSource, setDraftSource] = useState<string | null>(null);
  const [busy, setBusy] = useState<"preview" | "submit" | null>(null);
  const [errors, setErrors] = useState({ Form: "", YAML: "" });
  const formKey = JSON.stringify(form);

  useEffect(() => {
    if (ref.current?.showModal) ref.current.showModal();
    else ref.current?.setAttribute("open", "");
  }, []);

  const setError = (target: typeof tab, error: unknown) =>
    setErrors((previous) => ({ ...previous, [target]: error instanceof Error ? error.message : String(error) }));

  async function regenerate() {
    setBusy("preview");
    setError("YAML", "");
    try {
      const preview = await previewWorkload({ form });
      setDraft(preview.yaml);
      setDraftSource(formKey);
      setDraftDirty(false);
    } catch (err) {
      setError("YAML", err);
    } finally {
      setBusy(null);
    }
  }

  async function switchTab(next: typeof tab) {
    if (next === tab) return;
    setTab(next);
    if (next === "YAML" && !draftDirty && draftSource !== formKey) {
      await regenerate();
    } else if (next === "Form" && draftDirty) {
      setBusy("preview");
      try {
        const preview = await previewWorkload({ yaml: draft });
        if (preview.form) setForm(preview.form);
        setError("YAML", "");
      } catch (err) {
        setError("YAML", err);
      } finally {
        setBusy(null);
      }
    }
  }

  async function submit() {
    setBusy("submit");
    setError(tab, "");
    try {
      const { workloadId } = await createWorkload(tab === "Form" ? { form } : { yaml: draft });
      onDismiss();
      clusterStore.focusWorkload(workloadId);
    } catch (err) {
      setError(tab, err);
    } finally {
      setBusy(null);
    }
  }

  return (
    <dialog
      ref={ref}
      aria-labelledby={headingId}
      className="w-[calc(100%-2rem)] max-w-2xl rounded-xl border border-slate-700 bg-panel-900 p-0 text-slate-100 backdrop:bg-slate-950/75"
      onCancel={(event) => {
        event.preventDefault();
        if (busy !== "submit") onDismiss();
      }}
    >
      <form className="space-y-3 p-4" onSubmit={(event) => { event.preventDefault(); void submit(); }}>
        <div className="flex items-center justify-between gap-3">
          <h2 id={headingId} className="font-mono text-sm font-bold">Add Workload</h2>
          <button type="button" aria-label="Close" disabled={busy === "submit"} onClick={onDismiss} className={actionClass}>
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <div className="flex items-center gap-1.5">
          {(["Form", "YAML"] as const).map((mode) => (
            <button
              type="button"
              key={mode}
              aria-pressed={tab === mode}
              onClick={() => void switchTab(mode)}
              disabled={busy !== null}
              className={`${actionClass} ${tab === mode ? "border-cyan-500/60 bg-cyan-500/15 text-cyan-100" : ""}`}
            >
              {mode}
            </button>
          ))}
        </div>

        {tab === "Form" ? (
          <fieldset disabled={busy !== null} className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="space-y-1 text-xs text-slate-300">
              Workload type
              <select className={fieldClass} value={form.kind} onChange={(event) => setForm({ ...form, kind: event.target.value as WorkloadForm["kind"] })}>
                <option value="Job">Batch Job</option>
                <option value="Deployment">Deployment</option>
                <option value="JobSet" disabled={strategy !== "kueue"}>JobSet (Kueue)</option>
              </select>
            </label>
            <label className="space-y-1 text-xs text-slate-300">
              Name
              <input className={fieldClass} value={form.name} required maxLength={45} pattern="[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?"
                onChange={(event) => setForm({ ...form, name: event.target.value })} />
            </label>
            <label className="space-y-1 text-xs text-slate-300">
              {form.kind === "JobSet" ? "Workers (+1 leader)" : "Replicas"}
              <input className={fieldClass} type="number" min={1} max={32} required value={form.replicas || ""}
                onChange={(event) => setForm({ ...form, replicas: Number(event.target.value) })} />
            </label>
            <label className="space-y-1 text-xs text-slate-300">
              GPU resource
              <select
                className={fieldClass}
                value={form.gpuResource ?? ""}
                onChange={(event) => {
                  const gpuResource = (event.target.value || null) as WorkloadForm["gpuResource"];
                  setForm({ ...form, gpuResource, gpusPerReplica: gpuResource ? Math.max(form.gpusPerReplica, 1) : 0 });
                }}
              >
                <option value="">CPU only</option>
                {Object.entries(WORKLOAD_GPU_RESOURCES).map(([resource, label]) => (
                  <option key={resource} value={resource}>{label}</option>
                ))}
              </select>
            </label>
            {form.gpuResource && (
              <label className="space-y-1 text-xs text-slate-300">
                GPU units per replica
                <input className={fieldClass} type="number" min={1} max={8} required value={form.gpusPerReplica || ""}
                  onChange={(event) => setForm({ ...form, gpusPerReplica: Number(event.target.value) })} />
              </label>
            )}
          </fieldset>
        ) : (
          <div className="space-y-2">
            <button type="button" onClick={() => void regenerate()} disabled={busy !== null} className={actionClass}>
              Regenerate from form
            </button>
            <textarea
              aria-label="Workload YAML"
              spellCheck={false}
              required
              maxLength={32768}
              className={`${fieldClass} h-[min(25rem,48vh)] resize-y whitespace-pre`}
              value={draft}
              onChange={(event) => { setDraft(event.target.value); setDraftDirty(true); setError("YAML", ""); }}
              disabled={busy !== null}
            />
          </div>
        )}

        {errors[tab] && <p role="alert" className="max-h-28 overflow-auto text-xs text-rose-300">{errors[tab]}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" onClick={onDismiss} disabled={busy === "submit"} className={actionClass}>Cancel</button>
          <button type="submit" disabled={busy !== null} className={`${actionClass} border-cyan-500/60 bg-cyan-500/15 text-cyan-100`}>
            {busy === "preview" ? "Preparing…" : busy === "submit" ? "Creating…" : "Create workload"}
          </button>
        </div>
      </form>
    </dialog>
  );
}
