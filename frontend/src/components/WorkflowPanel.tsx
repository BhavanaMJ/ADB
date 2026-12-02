import { useState, type FormEvent } from "react";
import type {
  AcquiredSourceItem,
  DatasetSpecification,
  WorkflowRun,
  WorkflowRunDetail,
} from "../types/api";

interface WorkflowPanelProps {
  specifications: DatasetSpecification[];
  workflows: WorkflowRun[];
  activeDetail: WorkflowRunDetail | null;
  loading: boolean;
  acquiredItems?: AcquiredSourceItem[];
  onStartWorkflow: (
    specificationId: string,
    acquiredSourceItemIds?: string[]
  ) => Promise<void>;
  onSelectWorkflow: (workflowRunId: string) => Promise<void>;
  onRefreshWorkflow: (workflowRunId: string) => Promise<void>;
  onCancelWorkflow: (workflowRunId: string) => Promise<void>;
  onSupplyDecision: (
    workflowRunId: string,
    decision: Record<string, unknown>
  ) => Promise<void>;
}

export function WorkflowPanel({
  specifications,
  workflows,
  activeDetail,
  loading,
  acquiredItems = [],
  onStartWorkflow,
  onSelectWorkflow,
  onRefreshWorkflow,
  onCancelWorkflow,
  onSupplyDecision,
}: WorkflowPanelProps) {
  const [selectedSpecId, setSelectedSpecId] = useState<string>("");
  const [selectedAcquiredIds, setSelectedAcquiredIds] = useState<string[]>([]);
  const [decisionNote, setDecisionNote] = useState("");
  const [busy, setBusy] = useState(false);

  const effectiveSpecId = selectedSpecId || specifications[0]?.id || "";
  const selectableItems = acquiredItems.filter(
    (item) => item.acquisition_status === "acquired"
  );

  function toggleAcquiredItem(id: string) {
    setSelectedAcquiredIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]
    );
  }

  async function handleStart() {
    if (!effectiveSpecId) return;
    setBusy(true);
    try {
      await onStartWorkflow(effectiveSpecId, selectedAcquiredIds);
    } finally {
      setBusy(false);
    }
  }

  async function handleDecisionSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!activeDetail || !decisionNote.trim()) return;
    setBusy(true);
    try {
      await onSupplyDecision(activeDetail.id, {
        clarification: decisionNote.trim(),
      });
      setDecisionNote("");
    } finally {
      setBusy(false);
    }
  }

  const canCancel =
    activeDetail &&
    (activeDetail.status === "pending" ||
      activeDetail.status === "running" ||
      activeDetail.status === "waiting_for_input");

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
          Dataset Workflows ({workflows.length})
        </h3>
        <div className="flex items-center gap-2">
          <select
            aria-label="Specification for Workflow"
            value={effectiveSpecId}
            onChange={(e) => setSelectedSpecId(e.target.value)}
            disabled={specifications.length === 0}
            className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
          >
            {specifications.length === 0 ? (
              <option value="">No specifications</option>
            ) : (
              specifications.map((s) => (
                <option key={s.id} value={s.id}>
                  v{s.version} — {s.dataset_name}
                </option>
              ))
            )}
          </select>
          <button
            type="button"
            disabled={!effectiveSpecId || busy}
            onClick={() => void handleStart()}
            className="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            Start Workflow
          </button>
        </div>
      </div>

      {selectableItems.length > 0 && (
        <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 space-y-2">
          <div className="text-xs font-medium text-slate-300">
            Optional Acquired Sources ({selectedAcquiredIds.length} selected)
          </div>
          <div className="flex flex-wrap gap-2">
            {selectableItems.map((item) => (
              <label
                key={item.id}
                className="flex items-center gap-1.5 rounded border border-slate-800 bg-slate-900 px-2 py-1 text-xs text-slate-200 cursor-pointer"
              >
                <input
                  type="checkbox"
                  checked={selectedAcquiredIds.includes(item.id)}
                  onChange={() => toggleAcquiredItem(item.id)}
                />
                <span>
                  {item.title} ({item.provider})
                </span>
              </label>
            ))}
          </div>
        </div>
      )}

      {loading ? (
        <p className="text-xs text-slate-400">Loading workflows...</p>
      ) : workflows.length === 0 ? (
        <p className="text-xs text-slate-400">
          No workflows started yet. Create a specification and start a workflow.
        </p>
      ) : (
        <div className="flex flex-wrap gap-2">
          {workflows.map((wf) => (
            <button
              key={wf.id}
              type="button"
              onClick={() => void onSelectWorkflow(wf.id)}
              className={`rounded-lg border px-3 py-1.5 text-xs ${
                activeDetail?.id === wf.id
                  ? "border-indigo-500 bg-indigo-500/15 text-white"
                  : "border-slate-800 bg-slate-950 text-slate-300 hover:border-slate-700"
              }`}
            >
              {wf.status} {wf.current_stage ? `(${wf.current_stage})` : ""}
            </button>
          ))}
        </div>
      )}

      {activeDetail && (
        <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4 space-y-3 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <span className="font-semibold text-white">
                Status: {activeDetail.status}
              </span>
              {activeDetail.current_stage && (
                <span className="ml-2 text-indigo-300">
                  Stage: {activeDetail.current_stage}
                </span>
              )}
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => void onRefreshWorkflow(activeDetail.id)}
                className="rounded border border-slate-700 px-2 py-1 text-slate-300 hover:border-slate-500"
              >
                Refresh
              </button>
              {canCancel && (
                <button
                  type="button"
                  onClick={() => void onCancelWorkflow(activeDetail.id)}
                  className="rounded border border-rose-500/40 bg-rose-500/10 px-2 py-1 text-rose-300 hover:bg-rose-500/20"
                >
                  Cancel Workflow
                </button>
              )}
            </div>
          </div>

          {activeDetail.status === "waiting_for_input" && (
            <form
              onSubmit={handleDecisionSubmit}
              className="rounded border border-amber-500/40 bg-amber-500/10 p-3 space-y-2"
            >
              <p className="font-semibold text-amber-300">
                Action Required: Workflow Waiting for Input
              </p>
              <pre className="whitespace-pre-wrap text-[11px] text-amber-100">
                {JSON.stringify(activeDetail.clarification_request, null, 2)}
              </pre>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={decisionNote}
                  onChange={(e) => setDecisionNote(e.target.value)}
                  placeholder="Provide clarification or approval decision"
                  className="flex-1 rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
                />
                <button
                  type="submit"
                  disabled={busy}
                  className="rounded bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-500"
                >
                  Submit Decision
                </button>
              </div>
            </form>
          )}

          {activeDetail.warnings.length > 0 && (
            <div className="rounded border border-amber-500/30 bg-amber-500/5 p-2 text-amber-300">
              Warnings: {activeDetail.warnings.join(" | ")}
            </div>
          )}

          {activeDetail.errors.length > 0 && (
            <div className="rounded border border-rose-500/30 bg-rose-500/5 p-2 text-rose-300">
              Errors: {activeDetail.errors.join(" | ")}
            </div>
          )}

          {activeDetail.agent_runs.length > 0 && (
            <div className="space-y-1">
              <p className="font-semibold text-slate-300">Agent Executions</p>
              <ul className="space-y-1">
                {activeDetail.agent_runs.map((ar) => (
                  <li
                    key={ar.id}
                    className="flex items-center justify-between rounded border border-slate-800 bg-slate-900/60 px-2.5 py-1.5"
                  >
                    <span className="font-mono text-indigo-300">
                      {ar.agent_name} (#{ar.attempt})
                    </span>
                    <span className="text-slate-300">
                      {ar.status} · {ar.duration_ms}ms
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
