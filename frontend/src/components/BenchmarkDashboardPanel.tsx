import type { WorkflowBenchmarkResponse } from "../types/api";

interface BenchmarkDashboardPanelProps {
  benchmark: WorkflowBenchmarkResponse | null;
  loading: boolean;
}

export function BenchmarkDashboardPanel({
  benchmark,
  loading,
}: BenchmarkDashboardPanelProps) {
  const report = benchmark?.benchmark_report ?? null;
  const profile = report?.profile ?? benchmark?.dataset_profile ?? null;

  const distEntries = Object.entries(
    Object.keys(profile?.label_distribution ?? {}).length > 0
      ? (profile?.label_distribution ?? {})
      : (profile?.category_distribution ?? {})
  );
  const maxDistCount = Math.max(1, ...distEntries.map(([, count]) => count));

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-white">
          Benchmark & Dataset Profile
        </h3>
        {report && (
          <span className="text-xs font-mono text-slate-400">
            {report.dataset_type} · {report.schema_id} ({report.schema_version})
          </span>
        )}
      </div>

      {loading ? (
        <p className="mt-3 text-xs text-slate-400">
          Loading benchmark report...
        </p>
      ) : !report || !profile ? (
        <p className="mt-3 text-xs text-slate-400">
          No benchmark report generated for the selected workflow yet.
        </p>
      ) : (
        <div className="mt-4 space-y-4">
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-slate-400">Unique / Total</p>
              <p className="mt-1 text-base font-semibold text-white">
                {profile.unique_records} / {profile.total_records}
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-slate-400">Schema Compliance</p>
              <p className="mt-1 text-base font-semibold text-emerald-300">
                {profile.schema_validity_percentage.toFixed(1)}%
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-slate-400">Dataset Size</p>
              <p className="mt-1 text-base font-semibold text-slate-200">
                {profile.dataset_size_bytes} B
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-3">
              <p className="text-slate-400">Leakage Findings</p>
              <p className="mt-1 text-base font-semibold text-amber-300">
                {report.leakage_findings.length}
              </p>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div className="space-y-2">
              <p className="text-xs font-medium text-slate-300">
                Quality Metrics
              </p>
              <div className="space-y-1.5">
                {report.quality_metrics.map((m) => (
                  <div
                    key={m.name}
                    className="rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs"
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-mono text-indigo-300">{m.name}</span>
                      <span className="font-semibold text-white">
                        {m.value !== null ? `${m.value} (${m.unit})` : "N/A"}
                      </span>
                    </div>
                    <p className="mt-0.5 text-[11px] text-slate-400">
                      {m.interpretation}
                    </p>
                  </div>
                ))}
              </div>
            </div>

            <div className="space-y-3">
              <div>
                <p className="text-xs font-medium text-slate-300">
                  Category / Label Distribution
                </p>
                {distEntries.length === 0 ? (
                  <p className="mt-1 text-xs text-slate-400">
                    No category or label values recorded.
                  </p>
                ) : (
                  <div className="mt-2 space-y-1.5">
                    {distEntries.map(([label, count]) => (
                      <div key={label} className="text-xs">
                        <div className="flex justify-between text-slate-300">
                          <span>{label}</span>
                          <span className="font-mono">{count}</span>
                        </div>
                        <div className="mt-0.5 h-1.5 w-full rounded bg-slate-800">
                          <div
                            className="h-1.5 rounded bg-indigo-500"
                            style={{
                              width: `${Math.round((count / maxDistCount) * 100)}%`,
                            }}
                          />
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div>
                <p className="text-xs font-medium text-slate-300">
                  Unsupported Metrics
                </p>
                {report.unsupported_metrics.length === 0 ? (
                  <p className="mt-1 text-xs text-slate-400">None.</p>
                ) : (
                  <ul className="mt-1 space-y-1 text-xs text-slate-400">
                    {report.unsupported_metrics.map((um) => (
                      <li
                        key={um.name}
                        className="rounded border border-slate-800 bg-slate-950/50 px-2.5 py-1.5"
                      >
                        <span className="font-mono text-amber-300">
                          {um.name}
                        </span>{" "}
                        ({um.status}): {um.interpretation}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}

