import { useState } from "react";
import type { ChatGPTReviewResult, WorkflowExportsResponse } from "../types/api";

interface ReviewStatusPanelProps {
  exportsData: WorkflowExportsResponse | null;
  workflowRunId: string | null;
  onImportReviewResult: (
    workflowRunId: string,
    payload: ChatGPTReviewResult
  ) => Promise<void>;
}

const STATE_LABELS: Record<string, string> = {
  not_generated: "Review Package Not Generated",
  review_pending: "Review Pending (Independent QA Not Yet Imported)",
  review_approved: "Independent Review Imported: Approved",
  review_needs_revision: "Independent Review Imported: Needs Revision",
  review_blocked: "Independent Review Imported: Blocked",
};

export function ReviewStatusPanel({
  exportsData,
  workflowRunId,
  onImportReviewResult,
}: ReviewStatusPanelProps) {
  const [rawJson, setRawJson] = useState("");
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);

  const reviewState = exportsData?.review_state ?? "not_generated";
  const latest = exportsData?.latest_review_result ?? null;

  async function handleImport(e: React.FormEvent) {
    e.preventDefault();
    if (!workflowRunId || !rawJson.trim()) return;
    setImportError(null);
    setImporting(true);
    try {
      const parsed = JSON.parse(rawJson) as ChatGPTReviewResult;
      await onImportReviewResult(workflowRunId, parsed);
      setRawJson("");
    } catch (err: unknown) {
      setImportError(
        err instanceof Error ? err.message : "Failed to import review result"
      );
    } finally {
      setImporting(false);
    }
  }

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-white">
            Independent ChatGPT QA Review
          </h3>
          <p className="mt-0.5 text-[11px] text-slate-400">
            Separate from automated validation; generating a review package does
            not approve the dataset.
          </p>
        </div>
        <span className="rounded-full border border-slate-700 bg-slate-800 px-2.5 py-0.5 text-xs text-slate-200">
          {STATE_LABELS[reviewState] ?? reviewState}
        </span>
      </div>

      {exportsData?.review_package_checksum && (
        <p className="mt-3 text-xs font-mono text-slate-400 break-all">
          Package SHA-256: {exportsData.review_package_checksum}
        </p>
      )}

      {latest && (
        <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs space-y-1">
          <p className="text-slate-200">
            <span className="font-semibold">Status:</span>{" "}
            {latest.review_status} ·{" "}
            <span className="font-semibold">Reviewer:</span>{" "}
            {latest.reviewer_type}
          </p>
          <p className="text-slate-400">
            Reviewed At: {latest.reviewed_at} · Findings:{" "}
            {latest.findings.length}
          </p>
        </div>
      )}

      {exportsData?.review_package_exists && workflowRunId && (
        <form onSubmit={(e) => void handleImport(e)} className="mt-4 space-y-2">
          <label className="block text-xs font-medium text-slate-300">
            Import CHATGPT_REVIEW_RESULT.json
          </label>
          <textarea
            rows={4}
            value={rawJson}
            onChange={(e) => setRawJson(e.target.value)}
            placeholder="Paste validated CHATGPT_REVIEW_RESULT.json payload..."
            className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2 text-xs font-mono text-slate-200"
          />
          {importError && (
            <p className="text-xs text-rose-300">{importError}</p>
          )}
          <button
            type="submit"
            disabled={importing || !rawJson.trim()}
            className="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            {importing ? "Importing..." : "Import Review Result"}
          </button>
        </form>
      )}
    </section>
  );
}
