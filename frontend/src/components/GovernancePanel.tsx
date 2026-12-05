import { useCallback, useEffect, useRef, useState } from "react";
import { apiClient } from "../api/client";
import type {
  AuditEventEntry,
  GateEvaluationResponse,
  IntendedUse,
  QualityDecisionValue,
  ReleaseRecord,
  ReviewCase,
  ReviewDecisionEntry,
  RightsDecisionValue,
  VerifiedEvidenceBundle,
  WorkflowRun,
} from "../types/api";

interface GovernancePanelProps {
  projectId: string;
  workflows: WorkflowRun[];
  activeWorkflowId: string | null;
}

type DetailTab =
  | "overview"
  | "evidence"
  | "quality"
  | "provenance"
  | "rights"
  | "chatgpt"
  | "gates"
  | "audit";

const TABS: Array<{ id: DetailTab; label: string }> = [
  { id: "overview", label: "Overview" },
  { id: "evidence", label: "Dataset Evidence" },
  { id: "quality", label: "Quality Review" },
  { id: "provenance", label: "Source Provenance" },
  { id: "rights", label: "Rights Review" },
  { id: "chatgpt", label: "ChatGPT Findings" },
  { id: "gates", label: "Release Gates" },
  { id: "audit", label: "Audit History" },
];

export function GovernancePanel({
  projectId,
  workflows,
  activeWorkflowId,
}: GovernancePanelProps) {
  const [cases, setCases] = useState<ReviewCase[]>([]);
  const [releases, setReleases] = useState<ReleaseRecord[]>([]);
  const [selectedCase, setSelectedCase] = useState<ReviewCase | null>(null);
  const [evidence, setEvidence] = useState<VerifiedEvidenceBundle | null>(null);
  const [gates, setGates] = useState<GateEvaluationResponse | null>(null);
  const [auditEvents, setAuditEvents] = useState<AuditEventEntry[]>([]);

  const [activeTab, setActiveTab] = useState<DetailTab>("overview");
  const [loadingQueue, setLoadingQueue] = useState(false);
  const [loadingDetails, setLoadingDetails] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);

  // Create case form state
  const [createWorkflowId, setCreateWorkflowId] = useState(
    activeWorkflowId ?? workflows[0]?.id ?? ""
  );
  const [exportVersion, setExportVersion] = useState(1);
  const [intendedUse, setIntendedUse] =
    useState<IntendedUse>("internal_evaluation");
  const [operatorId, setOperatorId] = useState("reviewer-1");

  // Quality decision form
  const [qualityDecision, setQualityDecision] =
    useState<QualityDecisionValue>("approved");
  const [qualityRationale, setQualityRationale] = useState("");

  // Rights decision draft per acquired_source_item_id
  const [rightsDraft, setRightsDraft] = useState<
    Record<
      string,
      {
        commercial: RightsDecisionValue;
        redistribution: RightsDecisionValue;
        attribution: string;
        rationale: string;
      }
    >
  >({});

  // ChatGPT finding disposition
  const [findingRationale, setFindingRationale] = useState("");
  const [submittingFinding, setSubmittingFinding] = useState<{
    index: number;
    disposition: "accepted" | "rejected" | "changes_requested";
  } | null>(null);

  // Release approval & withdrawal
  const [releaseRationale, setReleaseRationale] = useState("");
  const [withdrawTargetId, setWithdrawTargetId] = useState<string | null>(null);
  const [withdrawReason, setWithdrawReason] = useState("");

  useEffect(() => {
    if (activeWorkflowId) {
      setCreateWorkflowId(activeWorkflowId);
    } else if (workflows.length > 0 && !createWorkflowId) {
      setCreateWorkflowId(workflows[0].id);
    }
  }, [activeWorkflowId, workflows, createWorkflowId]);

  const loadQueue = useCallback(async () => {
    setLoadingQueue(true);
    setError(null);
    try {
      const [rawCases, rawReleases] = await Promise.all([
        apiClient.listReviewCases({ project_id: projectId }),
        apiClient.listReleases({ project_id: projectId }),
      ]);
      const caseList = Array.isArray(rawCases) ? rawCases : [];
      const releaseList = Array.isArray(rawReleases) ? rawReleases : [];
      setCases(caseList);
      setReleases(releaseList);
      if (caseList.length > 0) {
        setSelectedCase((prev) =>
          prev ? (caseList.find((c) => c.id === prev.id) ?? caseList[0]) : caseList[0]
        );
      } else {
        setSelectedCase(null);
      }
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to load governance queue."
      );
    } finally {
      setLoadingQueue(false);
    }
  }, [projectId]);

  const loadCaseDetails = useCallback(
    async (reviewCase: ReviewCase, options?: { silent?: boolean }) => {
      if (!options?.silent) {
        setLoadingDetails(true);
      }
      setError(null);
      try {
        const [ev, gateRes, audit] = await Promise.all([
          apiClient.getReviewEvidence(reviewCase.id),
          apiClient.evaluateReleaseGates(reviewCase.id),
          apiClient.getReviewAuditHistory(reviewCase.id),
        ]);
        setEvidence(ev);
        setGates(gateRes);
        setAuditEvents(audit);
        const nextDraft: Record<
          string,
          {
            commercial: RightsDecisionValue;
            redistribution: RightsDecisionValue;
            attribution: string;
            rationale: string;
          }
        > = {};
        for (const rr of reviewCase.rights_reviews) {
          nextDraft[rr.acquired_source_item_id] = {
            commercial: rr.commercial_use_decision,
            redistribution: rr.redistribution_decision,
            attribution: rr.attribution_requirements ?? "",
            rationale: rr.rationale ?? "",
          };
        }
        setRightsDraft(nextDraft);
      } catch (err) {
        setError(
          err instanceof Error ? err.message : "Failed to load review evidence."
        );
      } finally {
        if (!options?.silent) {
          setLoadingDetails(false);
        }
      }
    },
    []
  );

  useEffect(() => {
    void loadQueue();
  }, [loadQueue]);

  const selectedCaseId = selectedCase?.id ?? null;
  const selectedCaseRef = useRef<ReviewCase | null>(selectedCase);
  selectedCaseRef.current = selectedCase;

  useEffect(() => {
    if (selectedCaseId && selectedCaseRef.current) {
      void loadCaseDetails(selectedCaseRef.current);
    } else if (!selectedCaseId) {
      setEvidence(null);
      setGates(null);
      setAuditEvents([]);
    }
  }, [selectedCaseId, loadCaseDetails]);

  const handleCreateCase = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!createWorkflowId || !operatorId.trim()) {
      setError("Workflow and operator ID are required.");
      return;
    }
    setError(null);
    setStatusMessage(null);
    try {
      const created = await apiClient.createReviewCase({
        project_id: projectId,
        workflow_run_id: createWorkflowId,
        export_version: exportVersion,
        intended_use: intendedUse,
        operator_id: operatorId.trim(),
      });
      setStatusMessage(
        `Review case ${created.id.slice(0, 8)} ready for v${created.export_version} (${created.intended_use}).`
      );
      await loadQueue();
      setSelectedCase(created);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to create review case."
      );
    }
  };

  const handleQualitySubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedCase) return;
    if (
      (qualityDecision === "changes_requested" ||
        qualityDecision === "rejected") &&
      !qualityRationale.trim()
    ) {
      setError(
        "A written rationale is required when requesting changes or rejecting quality."
      );
      return;
    }
    setError(null);
    setStatusMessage(null);
    try {
      const updated = await apiClient.recordQualityDecision(selectedCase.id, {
        operator_id: operatorId.trim() || "reviewer-1",
        decision: qualityDecision,
        rationale: qualityRationale.trim(),
      });
      setSelectedCase(updated);
      setStatusMessage(`Quality decision recorded: ${updated.quality_review_status}`);
      await loadQueue();
      await loadCaseDetails(updated);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to record quality decision."
      );
    }
  };

  const handleSaveRights = async (itemId: string) => {
    if (!selectedCase) return;
    const draft = rightsDraft[itemId];
    if (!draft || !draft.rationale.trim()) {
      setError("Rights decision rationale is required.");
      return;
    }
    setError(null);
    setStatusMessage(null);
    try {
      const updated = await apiClient.recordRightsDecisions(selectedCase.id, {
        operator_id: operatorId.trim() || "reviewer-1",
        decisions: [
          {
            acquired_source_item_id: itemId,
            commercial_use_decision: draft.commercial,
            redistribution_decision: draft.redistribution,
            attribution_requirements: draft.attribution || null,
            rationale: draft.rationale.trim(),
          },
        ],
      });
      setSelectedCase(updated);
      setStatusMessage(`Rights decision saved for source item.`);
      await loadQueue();
      await loadCaseDetails(updated);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to save rights decision."
      );
    }
  };

  const handleFindingDisposition = async (
    findingIndex: number,
    disposition: "accepted" | "rejected" | "changes_requested"
  ) => {
    if (!selectedCase || submittingFinding !== null) return;
    if (!findingRationale.trim()) {
      setError("Provide a rationale for the ChatGPT finding disposition.");
      return;
    }
    setSubmittingFinding({ index: findingIndex, disposition });
    setError(null);
    setStatusMessage(null);
    try {
      const updated = await apiClient.recordChatGPTFindingDisposition(
        selectedCase.id,
        {
          operator_id: operatorId.trim() || "reviewer-1",
          finding_index: findingIndex,
          disposition,
          rationale: findingRationale.trim(),
        }
      );
      setSelectedCase(updated);
      setCases((prev) => prev.map((c) => (c.id === updated.id ? updated : c)));
      const dispositionLabel =
        disposition === "accepted"
          ? "accepted"
          : disposition === "rejected"
            ? "dismissed"
            : "marked as changes requested";
      setStatusMessage(
        `Finding #${findingIndex + 1} disposition recorded (${dispositionLabel}).`
      );
      await loadCaseDetails(updated, { silent: true });
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to record finding disposition."
      );
    } finally {
      setSubmittingFinding(null);
    }
  };

  const handleApproveRelease = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedCase) return;
    if (!releaseRationale.trim()) {
      setError("Release approval rationale is required.");
      return;
    }
    setError(null);
    setStatusMessage(null);
    try {
      const rel = await apiClient.approveRelease(selectedCase.id, {
        operator_id: operatorId.trim() || "reviewer-1",
        rationale: releaseRationale.trim(),
        confirm_legal_disclaimer_acknowledged: true,
      });
      setStatusMessage(
        `Release approved for v${rel.export_version} (${rel.intended_use}). Snapshot SHA: ${rel.snapshot_sha256.slice(0, 12)}...`
      );
      setReleaseRationale("");
      await loadQueue();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Release approval failed."
      );
    }
  };

  const handleWithdrawRelease = async (releaseId: string) => {
    if (!withdrawReason.trim()) {
      setError("Withdrawal reason is required.");
      return;
    }
    setError(null);
    setStatusMessage(null);
    try {
      await apiClient.withdrawRelease(releaseId, {
        operator_id: operatorId.trim() || "reviewer-1",
        reason: withdrawReason.trim(),
      });
      setWithdrawTargetId(null);
      setWithdrawReason("");
      setStatusMessage("Release withdrawn; audit event recorded.");
      await loadQueue();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to withdraw release."
      );
    }
  };

  const importedChatGPT = evidence?.chatgpt_review_imported as
    | {
        result?: {
          review_status?: string;
          findings?: Array<{
            severity: string;
            message: string;
            recommended_action?: string;
          }>;
        };
      }
    | null
    | undefined;
  const chatgptFindings = importedChatGPT?.result?.findings ?? [];

  return (
    <section
      aria-label="Review and Release Governance"
      className="rounded-xl border border-slate-800 bg-slate-900/60 p-6 space-y-5"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-semibold text-white">
            Human Review, Rights &amp; Release Governance
          </h2>
          <p className="text-xs text-slate-400">
            Evidence-bound review cases, per-source rights, server-side release
            gates, and immutable release snapshots. ADB does not provide legal
            certification or automatic marketplace publication.
          </p>
        </div>
        <button
          type="button"
          onClick={() => {
            void loadQueue();
            if (selectedCase) {
              void loadCaseDetails(selectedCase);
            }
          }}
          className="rounded-md border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700"
        >
          Refresh Governance
        </button>
      </div>

      {error && (
        <div
          role="alert"
          className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-4 py-2 text-xs text-rose-200"
        >
          {error}
        </div>
      )}
      {statusMessage && (
        <div className="rounded-lg border border-emerald-500/40 bg-emerald-950/30 px-4 py-2 text-xs text-emerald-200">
          {statusMessage}
        </div>
      )}

      {/* Create Review Case */}
      <form
        onSubmit={handleCreateCase}
        className="grid grid-cols-1 md:grid-cols-5 gap-3 rounded-lg border border-slate-800 bg-slate-950/50 p-3"
      >
        <label className="text-xs text-slate-300 space-y-1">
          <span>Workflow</span>
          <select
            aria-label="Governance Workflow"
            value={createWorkflowId}
            onChange={(e) => setCreateWorkflowId(e.target.value)}
            className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-white"
          >
            {workflows.length === 0 ? (
              <option value="">No workflows</option>
            ) : (
              workflows.map((wf) => (
                <option key={wf.id} value={wf.id}>
                  {wf.id.slice(0, 8)} ({wf.status})
                </option>
              ))
            )}
          </select>
        </label>
        <label className="text-xs text-slate-300 space-y-1">
          <span>Export Version</span>
          <input
            type="number"
            min={1}
            aria-label="Governance Export Version"
            value={exportVersion}
            onChange={(e) => setExportVersion(Number(e.target.value) || 1)}
            className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-white"
          />
        </label>
        <label className="text-xs text-slate-300 space-y-1">
          <span>Intended Use</span>
          <select
            aria-label="Intended Use"
            value={intendedUse}
            onChange={(e) => setIntendedUse(e.target.value as IntendedUse)}
            className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-white"
          >
            <option value="internal_evaluation">Internal Evaluation</option>
            <option value="non_commercial_research">
              Non-Commercial Research
            </option>
            <option value="commercial_use">Commercial Use</option>
            <option value="redistribution">Redistribution</option>
          </select>
        </label>
        <label className="text-xs text-slate-300 space-y-1">
          <span>Operator ID</span>
          <input
            type="text"
            aria-label="Operator ID"
            value={operatorId}
            onChange={(e) => setOperatorId(e.target.value)}
            className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-white"
          />
        </label>
        <div className="flex items-end">
          <button
            type="submit"
            disabled={!createWorkflowId}
            className="w-full rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            Open Review Case
          </button>
        </div>
      </form>

      {/* Review Queue */}
      <div>
        <h3 className="text-sm font-medium text-slate-200 mb-2">Review Queue</h3>
        {loadingQueue ? (
          <p className="text-xs text-slate-400">Loading review queue...</p>
        ) : cases.length === 0 ? (
          <p className="text-xs text-slate-400">
            No review cases opened for this project yet.
          </p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs text-slate-300 border-collapse">
              <thead>
                <tr className="border-b border-slate-800 text-slate-400">
                  <th className="py-2 pr-3">Export</th>
                  <th className="py-2 pr-3">Intended Use</th>
                  <th className="py-2 pr-3">Review Status</th>
                  <th className="py-2 pr-3">Quality</th>
                  <th className="py-2 pr-3">Rights</th>
                  <th className="py-2 pr-3">Blockers</th>
                  <th className="py-2">Action</th>
                </tr>
              </thead>
              <tbody>
                {cases.map((c) => (
                  <tr key={c.id} className="border-b border-slate-800/60">
                    <td className="py-2 pr-3 font-mono">
                      v{c.export_version} ({c.workflow_run_id.slice(0, 8)})
                    </td>
                    <td className="py-2 pr-3">{c.intended_use}</td>
                    <td className="py-2 pr-3">
                      <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] font-medium">
                        {c.review_status}
                      </span>
                    </td>
                    <td className="py-2 pr-3">{c.quality_review_status}</td>
                    <td className="py-2 pr-3">{c.rights_review_status}</td>
                    <td className="py-2 pr-3">{c.blockers.length}</td>
                    <td className="py-2">
                      <button
                        type="button"
                        onClick={() => setSelectedCase(c)}
                        className="text-indigo-400 hover:text-indigo-300 underline"
                      >
                        Inspect
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Selected Case Details */}
      {selectedCase && (
        <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-4 space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs text-slate-300">
              <span className="font-semibold text-white">
                Case {selectedCase.id.slice(0, 8)}
              </span>{" "}
              | v{selectedCase.export_version} | Digest:{" "}
              <span className="font-mono">
                {selectedCase.export_digest.slice(0, 12)}
              </span>{" "}
              | Status: <strong>{selectedCase.review_status}</strong>
            </div>
          </div>

          <div
            role="tablist"
            aria-label="Review Case Sections"
            className="flex flex-wrap gap-1.5 border-b border-slate-800 pb-2"
          >
            {TABS.map((t) => (
              <button
                key={t.id}
                type="button"
                role="tab"
                aria-selected={activeTab === t.id}
                onClick={() => setActiveTab(t.id)}
                className={`rounded px-2.5 py-1 text-xs font-medium ${
                  activeTab === t.id
                    ? "bg-indigo-600 text-white"
                    : "bg-slate-800 text-slate-300 hover:bg-slate-700"
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>

          {loadingDetails && !evidence ? (
            <p className="text-xs text-slate-400">Loading verified evidence...</p>
          ) : (
            <>
              {activeTab === "overview" && (
                <div className="space-y-2 text-xs text-slate-300">
                  <p>
                    Intended Use: <strong>{selectedCase.intended_use}</strong> |
                    Overall Approval:{" "}
                    <strong>{selectedCase.overall_approval_status}</strong>
                  </p>
                  <p>
                    Manifest SHA-256:{" "}
                    <span className="font-mono">
                      {selectedCase.manifest_checksum}
                    </span>
                  </p>
                  <p>
                    Dataset SHA-256:{" "}
                    <span className="font-mono">
                      {selectedCase.dataset_checksum}
                    </span>
                  </p>
                  {gates && !gates.release_eligible && (
                    <div className="rounded border border-amber-500/40 bg-amber-950/30 p-3 text-amber-200">
                      <p className="font-semibold">Release Blocked:</p>
                      <ul className="list-disc pl-4 mt-1 space-y-0.5">
                        {gates.blocking_reasons.map((r, i) => (
                          <li key={i}>{r}</li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              )}

              {activeTab === "evidence" && evidence && (
                <div className="space-y-2 text-xs text-slate-300">
                  <p>
                    Integrity Verified:{" "}
                    <strong>
                      {evidence.integrity_verified ? "YES" : "NO (BLOCKED)"}
                    </strong>
                  </p>
                  <p>
                    Dataset Card Present:{" "}
                    <strong>{evidence.dataset_card_present ? "Yes" : "Missing"}</strong>{" "}
                    | Synthetic Only:{" "}
                    <strong>{evidence.synthetic_only ? "Yes" : "No"}</strong>
                  </p>
                  {evidence.integrity_errors.length > 0 && (
                    <ul className="list-disc pl-4 text-rose-300">
                      {evidence.integrity_errors.map((e, i) => (
                        <li key={i}>{e}</li>
                      ))}
                    </ul>
                  )}
                  {evidence.missing_mandatory_reports.length > 0 && (
                    <p className="text-rose-300">
                      Missing Mandatory Reports:{" "}
                      {evidence.missing_mandatory_reports.join(", ")}
                    </p>
                  )}
                </div>
              )}

              {activeTab === "quality" && (
                <form onSubmit={handleQualitySubmit} className="space-y-3">
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    <label className="text-xs text-slate-300 space-y-1">
                      <span>Quality Decision</span>
                      <select
                        aria-label="Quality Decision"
                        value={qualityDecision}
                        onChange={(e) =>
                          setQualityDecision(
                            e.target.value as QualityDecisionValue
                          )
                        }
                        className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-white"
                      >
                        <option value="approved">Approved</option>
                        <option value="changes_requested">
                          Changes Requested
                        </option>
                        <option value="rejected">Rejected</option>
                      </select>
                    </label>
                    <label className="text-xs text-slate-300 space-y-1">
                      <span>Rationale (required for changes/reject)</span>
                      <input
                        type="text"
                        aria-label="Quality Rationale"
                        value={qualityRationale}
                        onChange={(e) => setQualityRationale(e.target.value)}
                        placeholder="Record quality review rationale"
                        className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-xs text-white"
                      />
                    </label>
                  </div>
                  <button
                    type="submit"
                    className="rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
                  >
                    Submit Quality Decision
                  </button>
                </form>
              )}

              {activeTab === "provenance" && evidence && (
                <div className="space-y-2 text-xs text-slate-300">
                  {evidence.acquired_sources.length === 0 ? (
                    <p>No acquired upstream sources in this export.</p>
                  ) : (
                    evidence.acquired_sources.map((src, idx) => (
                      <div
                        key={idx}
                        className="rounded border border-slate-800 bg-slate-900/70 p-2.5 space-y-1"
                      >
                        <p className="font-medium text-white">
                          {String(src.title ?? src.provider_item_id)} (
                          {String(src.provider)})
                        </p>
                        <p>
                          Creator: {String(src.creator ?? "Unknown")} | License:{" "}
                          {String(src.reported_license ?? "Unknown")} (
                          {String(src.license_evidence_status)})
                        </p>
                        <p>
                          Provenance Verified:{" "}
                          <strong>
                            {src.provenance_verified ? "Verified" : "Blocked"}
                          </strong>
                        </p>
                      </div>
                    ))
                  )}
                </div>
              )}

              {activeTab === "rights" && (
                <div className="space-y-3 text-xs text-slate-300">
                  {selectedCase.rights_reviews.length === 0 ? (
                    <p>
                      No acquired source items require rights review for this
                      export.
                    </p>
                  ) : (
                    selectedCase.rights_reviews.map((rr) => {
                      const draft = rightsDraft[rr.acquired_source_item_id] ?? {
                        commercial: rr.commercial_use_decision,
                        redistribution: rr.redistribution_decision,
                        attribution: rr.attribution_requirements ?? "",
                        rationale: rr.rationale ?? "",
                      };
                      return (
                        <div
                          key={rr.id}
                          className="rounded border border-slate-800 bg-slate-900/70 p-3 space-y-2"
                        >
                          <div className="flex flex-wrap justify-between gap-2">
                            <span className="font-medium text-white">
                              {rr.provider_item_id} ({rr.provider})
                            </span>
                            <span>
                              License: {rr.reported_license ?? "Unknown"} |
                              Evidence: {rr.license_evidence_status}
                            </span>
                          </div>
                          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                            <label className="space-y-1">
                              <span>Commercial Use Decision</span>
                              <select
                                aria-label={`Commercial Use ${rr.provider_item_id}`}
                                value={draft.commercial}
                                onChange={(e) =>
                                  setRightsDraft((prev) => ({
                                    ...prev,
                                    [rr.acquired_source_item_id]: {
                                      ...draft,
                                      commercial:
                                        e.target.value as RightsDecisionValue,
                                    },
                                  }))
                                }
                                className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-white"
                              >
                                <option value="pending">pending</option>
                                <option value="approved_with_conditions">
                                  approved_with_conditions
                                </option>
                                <option value="restricted">restricted</option>
                                <option value="rejected">rejected</option>
                                <option value="uncertain">uncertain</option>
                              </select>
                            </label>
                            <label className="space-y-1">
                              <span>Redistribution Decision</span>
                              <select
                                aria-label={`Redistribution ${rr.provider_item_id}`}
                                value={draft.redistribution}
                                onChange={(e) =>
                                  setRightsDraft((prev) => ({
                                    ...prev,
                                    [rr.acquired_source_item_id]: {
                                      ...draft,
                                      redistribution:
                                        e.target.value as RightsDecisionValue,
                                    },
                                  }))
                                }
                                className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1 text-white"
                              >
                                <option value="pending">pending</option>
                                <option value="approved_with_conditions">
                                  approved_with_conditions
                                </option>
                                <option value="restricted">restricted</option>
                                <option value="rejected">rejected</option>
                                <option value="uncertain">uncertain</option>
                              </select>
                            </label>
                          </div>
                          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                            <input
                              type="text"
                              aria-label={`Attribution ${rr.provider_item_id}`}
                              value={draft.attribution}
                              onChange={(e) =>
                                setRightsDraft((prev) => ({
                                  ...prev,
                                  [rr.acquired_source_item_id]: {
                                    ...draft,
                                    attribution: e.target.value,
                                  },
                                }))
                              }
                              placeholder="Attribution requirements"
                              className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-white"
                            />
                            <input
                              type="text"
                              aria-label={`Rights Rationale ${rr.provider_item_id}`}
                              value={draft.rationale}
                              onChange={(e) =>
                                setRightsDraft((prev) => ({
                                  ...prev,
                                  [rr.acquired_source_item_id]: {
                                    ...draft,
                                    rationale: e.target.value,
                                  },
                                }))
                              }
                              placeholder="Rights rationale (required)"
                              className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-white"
                            />
                          </div>
                          <button
                            type="button"
                            onClick={() =>
                              void handleSaveRights(rr.acquired_source_item_id)
                            }
                            className="rounded bg-indigo-600 px-3 py-1 text-xs font-medium text-white hover:bg-indigo-500"
                          >
                            Save Rights for {rr.provider_item_id}
                          </button>
                        </div>
                      );
                    })
                  )}
                </div>
              )}

              {activeTab === "chatgpt" && (
                <div className="space-y-3 text-xs text-slate-300">
                  {chatgptFindings.length === 0 ? (
                    <p>No imported ChatGPT review findings for this export.</p>
                  ) : (
                    <>
                      <input
                        type="text"
                        aria-label="Finding Disposition Rationale"
                        value={findingRationale}
                        onChange={(e) => setFindingRationale(e.target.value)}
                        placeholder="Rationale for finding disposition"
                        className="w-full rounded border border-slate-700 bg-slate-900 px-2 py-1.5 text-white"
                      />
                      {chatgptFindings.map((f, idx) => {
                        let recorded: ReviewDecisionEntry | undefined;
                        for (const dec of selectedCase.decisions ?? []) {
                          if (
                            dec.decision_category === "chatgpt_finding" &&
                            (dec.evidence_references ?? []).includes(
                              `finding:${idx}`
                            )
                          ) {
                            recorded = dec;
                          }
                        }
                        const isBusy = submittingFinding !== null;
                        const isThisAccepting =
                          submittingFinding?.index === idx &&
                          submittingFinding.disposition === "accepted";
                        const isThisDismissing =
                          submittingFinding?.index === idx &&
                          submittingFinding.disposition === "rejected";
                        const isThisRequesting =
                          submittingFinding?.index === idx &&
                          submittingFinding.disposition === "changes_requested";
                        const badgeClass =
                          recorded?.decision === "accepted"
                            ? "border-emerald-500/40 bg-emerald-500/15 text-emerald-300"
                            : recorded?.decision === "rejected"
                              ? "border-slate-600 bg-slate-800 text-slate-300"
                              : "border-amber-500/40 bg-amber-500/15 text-amber-300";
                        const badgeLabel =
                          recorded?.decision === "accepted"
                            ? "Accepted"
                            : recorded?.decision === "rejected"
                              ? "Dismissed"
                              : "Changes Requested";

                        return (
                          <div
                            key={idx}
                            className="rounded border border-slate-800 bg-slate-900/70 p-2.5 space-y-2"
                          >
                            <div className="flex flex-wrap items-start justify-between gap-2">
                              <p>
                                <strong>[{f.severity}]</strong> {f.message}
                              </p>
                              {recorded && (
                                <span
                                  className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${badgeClass}`}
                                >
                                  Disposition: {badgeLabel}
                                </span>
                              )}
                            </div>
                            {recorded && (
                              <p className="text-[11px] text-slate-400">
                                Recorded by{" "}
                                <span className="text-slate-200">
                                  {recorded.operator_id}
                                </span>
                                : &ldquo;{recorded.rationale}&rdquo;
                              </p>
                            )}
                            <div className="flex gap-2">
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() =>
                                  void handleFindingDisposition(idx, "accepted")
                                }
                                className="rounded bg-emerald-700 px-2 py-1 text-[11px] text-white hover:bg-emerald-600 disabled:opacity-50"
                              >
                                {isThisAccepting ? "Accepting..." : "Accept Finding"}
                              </button>
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() =>
                                  void handleFindingDisposition(idx, "rejected")
                                }
                                className="rounded bg-slate-700 px-2 py-1 text-[11px] text-white hover:bg-slate-600 disabled:opacity-50"
                              >
                                {isThisDismissing
                                  ? "Dismissing..."
                                  : "Dismiss Finding"}
                              </button>
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() =>
                                  void handleFindingDisposition(
                                    idx,
                                    "changes_requested"
                                  )
                                }
                                className="rounded bg-amber-700 px-2 py-1 text-[11px] text-white hover:bg-amber-600 disabled:opacity-50"
                              >
                                {isThisRequesting
                                  ? "Requesting..."
                                  : "Request Changes"}
                              </button>
                            </div>
                          </div>
                        );
                      })}
                    </>
                  )}
                </div>
              )}

              {activeTab === "gates" && gates && (
                <div className="space-y-3 text-xs text-slate-300">
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                    {gates.gates.map((g) => (
                      <div
                        key={g.gate_name}
                        className="rounded border border-slate-800 bg-slate-900/70 p-2.5"
                      >
                        <div className="flex justify-between">
                          <span className="font-medium text-white">
                            {g.gate_name}
                          </span>
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[11px] font-semibold">
                            {g.status}
                          </span>
                        </div>
                        <p className="mt-1 text-slate-400">
                          {g.reasons.join(" ")}
                        </p>
                      </div>
                    ))}
                  </div>

                  <form
                    onSubmit={handleApproveRelease}
                    className="rounded border border-slate-800 bg-slate-900/50 p-3 space-y-2"
                  >
                    <p className="font-medium text-white">
                      Release Approval (
                      {gates.release_eligible ? "Eligible" : "Blocked"})
                    </p>
                    <input
                      type="text"
                      aria-label="Release Approval Rationale"
                      value={releaseRationale}
                      onChange={(e) => setReleaseRationale(e.target.value)}
                      placeholder="Final release approval rationale"
                      className="w-full rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-white"
                    />
                    <button
                      type="submit"
                      disabled={!gates.release_eligible}
                      className="rounded bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-40"
                    >
                      Approve &amp; Freeze Release Snapshot
                    </button>
                  </form>
                </div>
              )}

              {activeTab === "audit" && (
                <div className="space-y-2 text-xs text-slate-300">
                  {auditEvents.length === 0 ? (
                    <p>No audit events recorded.</p>
                  ) : (
                    auditEvents.map((ev) => (
                      <div
                        key={ev.id}
                        className="rounded border border-slate-800 bg-slate-900/70 p-2"
                      >
                        <span className="font-semibold text-white">
                          {ev.event_type}
                        </span>{" "}
                        by <span className="font-mono">{ev.actor_id}</span> —{" "}
                        {ev.reason}
                      </div>
                    ))
                  )}
                </div>
              )}
            </>
          )}
        </div>
      )}

      {/* Immutable Releases */}
      {releases.length > 0 && (
        <div className="space-y-2">
          <h3 className="text-sm font-medium text-slate-200">
            Release Records
          </h3>
          {releases.map((rel) => (
            <div
              key={rel.id}
              className="rounded border border-slate-800 bg-slate-950/50 p-3 text-xs text-slate-300 space-y-1.5"
            >
              <div className="flex flex-wrap justify-between gap-2">
                <span>
                  <strong>v{rel.export_version}</strong> ({rel.intended_use}) —
                  Decision: <strong>{rel.release_decision}</strong>
                </span>
                <span className="font-mono">
                  Snapshot SHA: {rel.snapshot_sha256.slice(0, 16)}...
                </span>
              </div>
              {rel.release_decision === "approved" && (
                <div>
                  {withdrawTargetId === rel.id ? (
                    <div className="flex flex-wrap gap-2 mt-2">
                      <input
                        type="text"
                        aria-label="Withdrawal Reason"
                        value={withdrawReason}
                        onChange={(e) => setWithdrawReason(e.target.value)}
                        placeholder="Reason for withdrawal"
                        className="flex-1 rounded border border-slate-700 bg-slate-900 px-2 py-1 text-white"
                      />
                      <button
                        type="button"
                        onClick={() => void handleWithdrawRelease(rel.id)}
                        className="rounded bg-rose-700 px-2.5 py-1 text-white"
                      >
                        Confirm Withdrawal
                      </button>
                      <button
                        type="button"
                        onClick={() => setWithdrawTargetId(null)}
                        className="rounded bg-slate-700 px-2.5 py-1 text-white"
                      >
                        Cancel
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setWithdrawTargetId(rel.id)}
                      className="rounded border border-rose-500/40 px-2.5 py-1 text-rose-300 hover:bg-rose-950/40"
                    >
                      Withdraw Release
                    </button>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
