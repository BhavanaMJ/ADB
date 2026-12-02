import { useState } from "react";
import type {
  ChatGPTReviewResult,
  ReviewAcceptanceRequest,
  WorkflowExportsResponse,
} from "../types/api";

interface ReviewStatusPanelProps {
  exportsData: WorkflowExportsResponse | null;
  workflowRunId: string | null;
  onSelectExportVersion?: (version: number) => Promise<void>;
  onImportReviewResult: (
    workflowRunId: string,
    payload: ChatGPTReviewResult
  ) => Promise<void>;
  onAcceptReviewResult: (
    workflowRunId: string,
    payload: ReviewAcceptanceRequest
  ) => Promise<void>;
}

const STATE_LABELS: Record<string, string> = {
  not_generated: "Review Package Not Generated",
  review_pending: "Review Pending (Independent QA Not Yet Imported)",
  review_result_imported_unverified:
    "Review Result Imported (Unverified — Operator Acceptance Required)",
  review_accepted: "Review Accepted by Operator (commercial_ready=false)",
  review_needs_revision: "Independent Review: Needs Revision",
  review_blocked: "Independent Review: Blocked",
};

export function ReviewStatusPanel({
  exportsData,
  workflowRunId,
  onSelectExportVersion,
  onImportReviewResult,
  onAcceptReviewResult,
}: ReviewStatusPanelProps) {
  const [rawJson, setRawJson] = useState("");
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);

  const [operatorId, setOperatorId] = useState("");
  const [confirmReviewed, setConfirmReviewed] = useState(false);
  const [accepting, setAccepting] = useState(false);
  const [acceptError, setAcceptError] = useState<string | null>(null);

  const reviewState = exportsData?.review_state ?? "not_generated";
  const exportVersion = exportsData?.export_version ?? 1;
  const availableVersions = exportsData?.available_export_versions ?? [];
  const latest = exportsData?.latest_review_result ?? null;
  const acceptance = exportsData?.latest_acceptance ?? null;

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

  async function handleAccept(e: React.FormEvent) {
    e.preventDefault();
    if (!workflowRunId || !latest || !operatorId.trim() || !confirmReviewed) {
      return;
    }
    setAcceptError(null);
    setAccepting(true);
    try {
      await onAcceptReviewResult(workflowRunId, {
        export_version: latest.export_version ?? exportVersion,
        review_result_id: latest.review_result_id,
        review_package_checksum: latest.result.review_package_checksum,
        operator_id: operatorId.trim(),
        confirm_operator_reviewed: confirmReviewed,
      });
      setConfirmReviewed(false);
    } catch (err: unknown) {
      setAcceptError(
        err instanceof Error ? err.message : "Failed to accept review result"
      );
    } finally {
      setAccepting(false);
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
            Separate from automated validation; importing an external result is
            unverified until explicitly accepted by an operator.
          </p>
        </div>
        <div className="flex items-center gap-2">
          {availableVersions.length > 0 && onSelectExportVersion && (
            <select
              aria-label="Export Version"
              value={exportVersion}
              onChange={(e) =>
                void onSelectExportVersion(Number(e.target.value))
              }
              className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 text-xs text-slate-200"
            >
              {availableVersions.map((ver) => (
                <option key={ver} value={ver}>
                  v{ver}
                </option>
              ))}
            </select>
          )}
          <span className="rounded-full border border-slate-700 bg-slate-800 px-2.5 py-0.5 text-xs text-slate-200">
            {STATE_LABELS[reviewState] ?? reviewState}
          </span>
        </div>
      </div>

      {exportsData?.review_package_checksum && (
        <div className="mt-3 text-xs font-mono text-slate-400 break-all space-y-0.5">
          <p>
            Export Version: v{exportVersion}
            {exportsData.review_package_path
              ? ` · ${exportsData.review_package_path}`
              : ""}
          </p>
          <p>Package SHA-256: {exportsData.review_package_checksum}</p>
        </div>
      )}

      {latest && (
        <div className="mt-3 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs space-y-1">
          <p className="text-slate-200">
            <span className="font-semibold">Submitted Status:</span>{" "}
            {latest.result.review_status} ·{" "}
            <span className="font-semibold">Reviewer:</span>{" "}
            {latest.result.reviewer_type} ·{" "}
            <span className="font-semibold">Operator Verified:</span>{" "}
            {acceptance ? "Yes" : "No (Unverified)"}
          </p>
          <p className="text-slate-400">
            Review ID: <span className="font-mono">{latest.review_result_id}</span>{" "}
            · Findings: {latest.result.findings.length}
          </p>
          {acceptance && (
            <p className="text-emerald-300">
              Accepted by <span className="font-mono">{acceptance.operator_id}</span>{" "}
              at {acceptance.accepted_at}
            </p>
          )}
        </div>
      )}

      {latest && !acceptance && workflowRunId && (
        <form
          onSubmit={(e) => void handleAccept(e)}
          className="mt-3 rounded-lg border border-amber-500/30 bg-amber-500/5 p-3 space-y-2 text-xs"
        >
          <p className="font-medium text-amber-200">
            Explicit Operator Acceptance Required
          </p>
          <input
            type="text"
            value={operatorId}
            onChange={(e) => setOperatorId(e.target.value)}
            placeholder="Operator ID (e.g. alice@org)"
            className="w-full rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
          />
          <label className="flex items-center gap-2 text-slate-300">
            <input
              type="checkbox"
              checked={confirmReviewed}
              onChange={(e) => setConfirmReviewed(e.target.checked)}
            />
            I confirm I reviewed the submitted findings and accept this result.
          </label>
          {acceptError && <p className="text-rose-300">{acceptError}</p>}
          <button
            type="submit"
            disabled={accepting || !operatorId.trim() || !confirmReviewed}
            className="rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-500 disabled:opacity-50"
          >
            {accepting ? "Accepting..." : "Accept Review Result"}
          </button>
        </form>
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
