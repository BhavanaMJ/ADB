import { useCallback, useEffect, useState } from "react";
import { apiClient } from "../api/client";
import type {
  DatasetIntelligenceReport,
  DatasetSpecification,
  IntelligenceFinding,
  RegenerationOutcome,
  SpecDiagnosticReport,
} from "../types/api";

interface IntelligencePanelProps {
  projectId: string;
  specifications: DatasetSpecification[];
  activeWorkflowId: string | null;
  canModify?: boolean;
}

function SeverityBadge({ severity }: { severity: IntelligenceFinding["severity"] }) {
  const cls =
    severity === "error"
      ? "border-rose-500/40 bg-rose-950/50 text-rose-200"
      : severity === "warning"
        ? "border-amber-500/40 bg-amber-950/50 text-amber-200"
        : "border-sky-500/40 bg-sky-950/50 text-sky-200";
  return (
    <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase ${cls}`}>
      {severity}
    </span>
  );
}

export function IntelligencePanel({
  projectId,
  specifications,
  activeWorkflowId,
  canModify = true,
}: IntelligencePanelProps) {
  const [selectedSpecId, setSelectedSpecId] = useState<string>("");
  const [specDiag, setSpecDiag] = useState<SpecDiagnosticReport | null>(null);
  const [reports, setReports] = useState<DatasetIntelligenceReport[]>([]);
  const [selectedReportId, setSelectedReportId] = useState<string>("");
  const [regenCategories, setRegenCategories] = useState<string>("");
  const [regenReason, setRegenReason] = useState<string>(
    "Fill missing or underrepresented categories"
  );
  const [maxAttempts, setMaxAttempts] = useState<number>(2);
  const [regenOutcome, setRegenOutcome] = useState<RegenerationOutcome | null>(null);
  const [busy, setBusy] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (specifications.length > 0 && !selectedSpecId) {
      setSelectedSpecId(specifications[0].id);
    }
  }, [specifications, selectedSpecId]);

  const loadReports = useCallback(async () => {
    try {
      const data = await apiClient.listIntelligenceReports(projectId);
      const list = Array.isArray(data) ? data : [];
      setReports(list);
      if (list.length > 0) {
        setSelectedReportId((prev) => prev || list[0].report_id);
      }
    } catch {
      setReports([]);
    }
  }, [projectId]);

  useEffect(() => {
    void loadReports();
  }, [loadReports]);

  const activeReport =
    reports.find((r) => r.report_id === selectedReportId) ?? reports[0] ?? null;

  async function handleRunSpecDiagnostics() {
    if (!selectedSpecId) return;
    setBusy(true);
    setError(null);
    try {
      const diag = await apiClient.runSpecDiagnostics(projectId, selectedSpecId);
      setSpecDiag(diag);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to run specification diagnostics."
      );
    } finally {
      setBusy(false);
    }
  }

  async function handleAnalyzeDataset() {
    if (!selectedSpecId) return;
    setBusy(true);
    setError(null);
    try {
      const rep = await apiClient.analyzeDatasetIntelligence(projectId, {
        specification_id: selectedSpecId,
        workflow_run_id: activeWorkflowId ?? undefined,
      });
      setReports((prev) => [rep, ...prev]);
      setSelectedReportId(rep.report_id);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to analyze dataset intelligence."
      );
    } finally {
      setBusy(false);
    }
  }

  async function handleRegenerate() {
    if (!selectedSpecId) return;
    setBusy(true);
    setError(null);
    try {
      const cats = regenCategories
        .split(",")
        .map((c) => c.trim())
        .filter(Boolean);
      const outcome = await apiClient.regenerateDeficientRecords(projectId, {
        specification_id: selectedSpecId,
        workflow_run_id: activeWorkflowId ?? undefined,
        target_categories: cats,
        reason: regenReason.trim() || "Targeted coverage improvement",
        max_attempts: maxAttempts,
      });
      setRegenOutcome(outcome);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Targeted regeneration failed."
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-white">
            Dataset Intelligence &amp; Optimization (Phase 8)
          </h2>
          <p className="text-xs text-slate-400">
            Text &amp; tabular specification diagnostics, duplicate/anomaly/coverage
            analysis, versioned reports, and bounded targeted regeneration.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label="Intelligence Specification"
            value={selectedSpecId}
            onChange={(e) => setSelectedSpecId(e.target.value)}
            className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200"
          >
            {specifications.map((s) => (
              <option key={s.id} value={s.id}>
                {s.dataset_name} (v{s.version} · {s.dataset_type})
              </option>
            ))}
          </select>
          <button
            type="button"
            disabled={busy || !selectedSpecId}
            onClick={() => void handleRunSpecDiagnostics()}
            className="rounded border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 disabled:opacity-50"
          >
            Run Spec Diagnostics
          </button>
          {canModify && (
            <button
              type="button"
              disabled={busy || !selectedSpecId}
              onClick={() => void handleAnalyzeDataset()}
              className="rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
            >
              Analyze Dataset
            </button>
          )}
        </div>
      </div>

      {error && (
        <div
          role="alert"
          className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-200"
        >
          {error}
        </div>
      )}

      {specDiag && (
        <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-4 space-y-2">
          <div className="flex items-center justify-between text-xs">
            <span className="font-semibold text-slate-200">
              Specification Diagnostics ({specDiag.modality})
            </span>
            <span
              className={
                specDiag.valid_for_generation
                  ? "text-emerald-300"
                  : "text-rose-300"
              }
            >
              {specDiag.valid_for_generation
                ? "Ready for generation"
                : `${specDiag.error_count} blocking error(s)`}
            </span>
          </div>
          {specDiag.findings.length === 0 ? (
            <p className="text-xs text-slate-400">
              No specification issues detected.
            </p>
          ) : (
            <ul className="space-y-1.5">
              {specDiag.findings.map((f) => (
                <li
                  key={f.finding_id}
                  className="flex items-start justify-between gap-2 text-xs text-slate-300"
                >
                  <div>
                    <SeverityBadge severity={f.severity} />{" "}
                    <span className="font-medium text-white">{f.title}:</span>{" "}
                    {f.description}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {reports.length > 0 && activeReport && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-2">
              <span className="text-slate-400">Report Version:</span>
              <select
                aria-label="Intelligence Report Version"
                value={activeReport.report_id}
                onChange={(e) => setSelectedReportId(e.target.value)}
                className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200"
              >
                {reports.map((r) => (
                  <option key={r.report_id} value={r.report_id}>
                    v{r.report_version} · {r.modality} · {r.record_count} records
                  </option>
                ))}
              </select>
            </div>
            <span className="font-mono text-[11px] text-slate-400">
              Fingerprint: {activeReport.deterministic_fingerprint.slice(0, 12)}
            </span>
          </div>

          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-xs">
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <div className="text-slate-400">Records Analyzed</div>
              <div className="mt-1 text-base font-semibold text-white">
                {activeReport.record_count}
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <div className="text-slate-400">Duplicates</div>
              <div className="mt-1 text-base font-semibold text-white">
                {String(activeReport.duplicate_summary.exact_duplicate_count ?? 0)}
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <div className="text-slate-400">Measured Coverage</div>
              <div className="mt-1 text-base font-semibold text-white">
                {activeReport.coverage_analysis.measured_coverage_ratio !== null
                  ? `${Math.round(
                      activeReport.coverage_analysis.measured_coverage_ratio * 100
                    )}%`
                  : "N/A"}
              </div>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <div className="text-slate-400">Findings (E / W / I)</div>
              <div className="mt-1 text-base font-semibold text-white">
                {activeReport.findings_by_severity.error ?? 0} /{" "}
                {activeReport.findings_by_severity.warning ?? 0} /{" "}
                {activeReport.findings_by_severity.info ?? 0}
              </div>
            </div>
          </div>

          {activeReport.text_summary && (
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 text-xs text-slate-300 space-y-1">
              <div className="font-semibold text-white">Text Intelligence Summary</div>
              <div>
                Vocabulary: {activeReport.text_summary.vocabulary_size} · Type-Token
                Ratio: {activeReport.text_summary.type_token_ratio} · Near Duplicates:{" "}
                {activeReport.text_summary.near_duplicate_count} · Repeated Templates:{" "}
                {activeReport.text_summary.repeated_template_count}
              </div>
              {activeReport.text_summary.script_diagnostics && (
                <div className="text-[11px] text-slate-400">
                  Unicode Scripts — Kannada (U+0C80–U+0CFF):{" "}
                  {activeReport.text_summary.script_diagnostics.records_with_kannada}{" "}
                  rec(s) ({Math.round(activeReport.text_summary.script_diagnostics.kannada_char_ratio * 100)}
                  %) · Latin:{" "}
                  {activeReport.text_summary.script_diagnostics.records_with_latin}{" "}
                  rec(s) ({Math.round(activeReport.text_summary.script_diagnostics.latin_char_ratio * 100)}
                  %) · Mixed:{" "}
                  {activeReport.text_summary.script_diagnostics.records_mixed_kannada_latin}{" "}
                  rec(s) (script counts only; not language-ID or native fluency)
                </div>
              )}
            </div>
          )}

          {activeReport.tabular_summary && (
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 text-xs text-slate-300 space-y-1">
              <div className="font-semibold text-white">Tabular Intelligence Summary</div>
              <div>
                Columns: {activeReport.tabular_summary.column_count} · Duplicate Rows:{" "}
                {activeReport.tabular_summary.duplicate_row_count} · Constant Columns:{" "}
                {activeReport.tabular_summary.constant_columns.length} · Leakage
                Indicators: {activeReport.tabular_summary.leakage_indicator_count}
              </div>
            </div>
          )}

          {activeReport.findings.length > 0 && (
            <div className="space-y-2">
              <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                Quality &amp; Coverage Findings
              </h3>
              <ul className="space-y-1.5">
                {activeReport.findings.map((f) => (
                  <li
                    key={`${f.finding_id}-${f.title}`}
                    className="rounded border border-slate-800 bg-slate-950/50 px-3 py-2 text-xs text-slate-300"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-white">
                        <SeverityBadge severity={f.severity} /> {f.title}
                      </span>
                      <span className="text-[10px] uppercase text-slate-400">
                        {f.measurement_type}
                      </span>
                    </div>
                    <p className="mt-1 text-slate-300">{f.description}</p>
                    <p className="mt-0.5 text-indigo-300">
                      Recommendation: {f.recommended_action}
                    </p>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {activeReport.checks_not_performed.length > 0 && (
            <div className="text-[11px] text-slate-400">
              Checks not performed:{" "}
              {activeReport.checks_not_performed.join(" | ")}
            </div>
          )}
        </div>
      )}

      {canModify ? (
        <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-4 space-y-3">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
            Targeted Regeneration (Bounded &amp; Validated)
          </h3>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
            <input
              type="text"
              aria-label="Target Categories"
              placeholder="e.g. billing, cancellation"
              value={regenCategories}
              onChange={(e) => setRegenCategories(e.target.value)}
              className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
            />
            <input
              type="text"
              aria-label="Regeneration Reason"
              value={regenReason}
              onChange={(e) => setRegenReason(e.target.value)}
              className="rounded border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
            />
            <div className="flex items-center gap-2">
              <input
                type="number"
                aria-label="Max Attempts"
                min={1}
                max={5}
                value={maxAttempts}
                onChange={(e) => setMaxAttempts(Number(e.target.value))}
                className="w-20 rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
              />
              <button
                type="button"
                disabled={busy || !selectedSpecId}
                onClick={() => void handleRegenerate()}
                className="rounded bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
              >
                Regenerate Deficient
              </button>
            </div>
          </div>

          {regenOutcome && (
            <div className="rounded border border-slate-800 bg-slate-900/70 p-2.5 text-xs text-slate-200">
              Status: <strong>{regenOutcome.status}</strong> · Preserved:{" "}
              {regenOutcome.existing_accepted_preserved} · Newly Accepted:{" "}
              {regenOutcome.newly_accepted_count} · Rejected:{" "}
              {regenOutcome.total_rejected_count} · Attempts:{" "}
              {regenOutcome.attempts_executed}/{regenOutcome.max_attempts}
            </div>
          )}
        </div>
      ) : (
        <p className="text-xs text-slate-400">
          Read-only view: contributor or owner role is required to run dataset
          analysis or targeted regeneration.
        </p>
      )}
    </section>
  );
}

