import type { WorkflowQualityResponse } from "../types/api";

interface QualityDashboardPanelProps {
  quality: WorkflowQualityResponse | null;
  loading: boolean;
}

const STATUS_BADGE: Record<string, string> = {
  passed: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  passed_with_warnings: "border-amber-500/40 bg-amber-500/10 text-amber-300",
  failed: "border-rose-500/40 bg-rose-500/10 text-rose-300",
  blocked: "border-rose-500/50 bg-rose-500/20 text-rose-200",
};

const SEVERITY_BADGE: Record<string, string> = {
  error: "bg-rose-500/20 text-rose-300 border-rose-500/40",
  warning: "bg-amber-500/20 text-amber-300 border-amber-500/40",
  info: "bg-sky-500/20 text-sky-300 border-sky-500/40",
};

export function QualityDashboardPanel({
  quality,
  loading,
}: QualityDashboardPanelProps) {
  const report = quality?.validation_report ?? null;
  const dedup = quality?.deduplication_report?.metrics ?? null;

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-white">
          Dataset Quality & Validation
        </h3>
        {report && (
          <span
            className={`rounded-full border px-2.5 py-0.5 text-xs font-medium ${
              STATUS_BADGE[report.status] ??
              "border-slate-700 bg-slate-800 text-slate-300"
            }`}
          >
            {report.status}
          </span>
        )}
      </div>

      {loading ? (
        <p className="mt-3 text-xs text-slate-400">Loading quality report...</p>
      ) : !report ? (
        <p className="mt-3 text-xs text-slate-400">
          No validation report generated for the selected workflow yet.
        </p>
      ) : (
        <div className="mt-4 space-y-4">
          <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 text-xs">
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-slate-400">Total Records</p>
              <p className="mt-1 text-base font-semibold text-white">
                {report.total_records}
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-slate-400">Valid</p>
              <p className="mt-1 text-base font-semibold text-emerald-300">
                {report.valid_records}
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-slate-400">Invalid</p>
              <p className="mt-1 text-base font-semibold text-rose-300">
                {report.invalid_records}
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-slate-400">Duplicates Rejected</p>
              <p className="mt-1 text-base font-semibold text-amber-300">
                {dedup ? dedup.rejected_duplicate_count : 0}
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-slate-400">Warnings / Errors</p>
              <p className="mt-1 text-base font-semibold text-slate-200">
                {report.warning_count} / {report.error_count}
              </p>
            </div>
          </div>

          {report.findings.length > 0 ? (
            <div className="space-y-2">
              <p className="text-xs font-medium text-slate-300">
                Record-Level Findings ({report.findings.length})
              </p>
              <div className="max-h-56 overflow-y-auto space-y-2 pr-1">
                {report.findings.slice(0, 50).map((f, idx) => (
                  <div
                    key={`${f.rule_id}-${f.record_id ?? "ds"}-${idx}`}
                    className="rounded-lg border border-slate-800 bg-slate-950/70 p-2.5 text-xs"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <span
                        className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase ${
                          SEVERITY_BADGE[f.severity] ?? ""
                        }`}
                      >
                        {f.severity}
                      </span>
                      <span className="font-mono text-indigo-300">
                        {f.rule_id}
                      </span>
                      {f.record_id && (
                        <span className="font-mono text-slate-400">
                          record={f.record_id}
                        </span>
                      )}
                      {f.field && (
                        <span className="font-mono text-slate-400">
                          field={f.field}
                        </span>
                      )}
                    </div>
                    <p className="mt-1 text-slate-200">{f.message}</p>
                    <p className="mt-0.5 text-slate-400">
                      Action: {f.recommended_correction}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          ) : (
            <p className="text-xs text-emerald-300">
              All deterministic schema and quality checks passed with zero findings.
            </p>
          )}
        </div>
      )}
    </section>
  );
}

