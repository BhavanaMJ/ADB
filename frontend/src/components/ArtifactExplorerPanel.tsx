import { apiClient } from "../api/client";
import type { ArtifactType, DatasetArtifact } from "../types/api";

interface ArtifactExplorerPanelProps {
  artifacts: DatasetArtifact[];
  loading: boolean;
}

const ARTIFACT_GROUPS: Array<{ type: ArtifactType; label: string }> = [
  { type: "generation", label: "Generation" },
  { type: "quality", label: "Quality" },
  { type: "benchmark", label: "Benchmark" },
  { type: "packaging", label: "Packaging" },
  { type: "chatgpt_review", label: "ChatGPT Review" },
  { type: "release", label: "Release" },
];

export function ArtifactExplorerPanel({
  artifacts,
  loading,
}: ArtifactExplorerPanelProps) {
  const safeArtifacts = Array.isArray(artifacts) ? artifacts : [];
  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-semibold text-white">Artifact Explorer</h3>
        <span className="text-xs text-slate-400">
          {safeArtifacts.length} tracked artifact(s)
        </span>
      </div>

      {loading ? (
        <p className="mt-3 text-xs text-slate-400">Loading artifacts...</p>
      ) : safeArtifacts.length === 0 ? (
        <p className="mt-3 text-xs text-slate-400">
          No artifacts tracked for this project yet.
        </p>
      ) : (
        <div className="mt-4 space-y-4">
          {ARTIFACT_GROUPS.map(({ type, label }) => {
            const groupItems = safeArtifacts.filter(
              (a) => a.artifact_type === type
            );
            if (groupItems.length === 0) return null;
            return (
              <div key={type} className="space-y-1.5">
                <p className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                  {label} ({groupItems.length})
                </p>
                <div className="space-y-1.5">
                  {groupItems.map((item) => (
                    <div
                      key={item.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs"
                    >
                      <div className="min-w-0">
                        <p className="font-mono text-slate-200 truncate">
                          {item.relative_path}
                        </p>
                        <p className="text-[11px] text-slate-400">
                          wf={item.workflow_run_id.slice(0, 8)} ·{" "}
                          {item.artifact_format} · {item.file_size} B · v
                          {item.version} · sha256:{" "}
                          {item.sha256_checksum.slice(0, 12)}...
                        </p>
                      </div>
                      <a
                        href={apiClient.getArtifactDownloadUrl(item.id)}
                        className="rounded-md border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-800"
                      >
                        Download
                      </a>
                    </div>
                  ))}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
