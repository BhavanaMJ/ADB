import { apiClient } from "../api/client";
import type { WorkflowExportsResponse } from "../types/api";

interface ExportDashboardPanelProps {
  exportsData: WorkflowExportsResponse | null;
  loading: boolean;
}

export function ExportDashboardPanel({
  exportsData,
  loading,
}: ExportDashboardPanelProps) {
  const manifest = exportsData?.export_manifest ?? null;
  const artifactsByPath = new Map(
    (exportsData?.artifacts ?? []).map((a) => [a.relative_path, a])
  );

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-white">
          Exports & Packaging
        </h3>
        {manifest && (
          <span className="rounded-full border border-slate-700 bg-slate-800 px-2.5 py-0.5 text-[11px] text-slate-300">
            commercial_ready={String(manifest.commercial_ready)} · release_ready=
            {String(manifest.release_ready)}
          </span>
        )}
      </div>

      {loading ? (
        <p className="mt-3 text-xs text-slate-400">Loading export manifest...</p>
      ) : !manifest ? (
        <p className="mt-3 text-xs text-slate-400">
          No verified exports generated for this workflow yet.
        </p>
      ) : (
        <div className="mt-4 space-y-3">
          <div className="flex flex-wrap gap-2 text-xs">
            {manifest.export_formats.map((fmt) => (
              <span
                key={fmt}
                className="rounded-md border border-indigo-500/40 bg-indigo-500/10 px-2.5 py-1 font-mono text-indigo-300"
              >
                {fmt}
              </span>
            ))}
            <span className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-300">
              Dataset Card: README.md
            </span>
            {exportsData?.review_package_exists && (
              <span className="rounded-md border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1 text-emerald-300">
                ChatGPT Review ZIP Ready
              </span>
            )}
          </div>

          <div className="space-y-2">
            {manifest.files.map((file) => {
              const artifact = artifactsByPath.get(file.relative_path);
              return (
                <div
                  key={file.relative_path}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs"
                >
                  <div>
                    <p className="font-mono text-slate-200">
                      {file.relative_path}
                    </p>
                    <p className="text-[11px] text-slate-400">
                      {file.format} · {file.record_count} records ·{" "}
                      {file.file_size} B · sha256:{" "}
                      {file.sha256_checksum.slice(0, 12)}...
                    </p>
                  </div>
                  {artifact ? (
                    <a
                      href={apiClient.getArtifactDownloadUrl(artifact.id)}
                      className="rounded-md border border-indigo-500/40 bg-indigo-500/10 px-2.5 py-1 text-xs font-medium text-indigo-300 hover:bg-indigo-500/20"
                    >
                      Download
                    </a>
                  ) : (
                    <span className="text-[11px] text-slate-500">
                      {file.verified ? "Verified" : "Unverified"}
                    </span>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
}

