import type { ProjectStorage } from "../types/api";

interface StorageInfoPanelProps {
  storage: ProjectStorage | null;
  loading: boolean;
}

export function StorageInfoPanel({ storage, loading }: StorageInfoPanelProps) {
  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
      <h3 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
        Workspace Storage
      </h3>

      {loading ? (
        <p className="mt-3 text-xs text-slate-400">Inspecting workspace...</p>
      ) : !storage ? (
        <p className="mt-3 text-xs text-slate-400">
          Select a project to inspect storage details.
        </p>
      ) : (
        <div className="mt-3 space-y-3 text-xs">
          <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
            <p className="text-slate-400">Workspace Path</p>
            <p className="mt-1 font-mono text-slate-200 break-all">
              {storage.usage.workspace_path}
            </p>
          </div>
          <div className="grid grid-cols-3 gap-2">
            <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
              <p className="text-slate-400">Status</p>
              <p className="mt-1 font-semibold text-emerald-400">
                {storage.usage.exists ? "Initialized" : "Missing"}
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
              <p className="text-slate-400">Directories</p>
              <p className="mt-1 font-semibold text-white">
                {storage.usage.directory_count}
              </p>
            </div>
            <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-3">
              <p className="text-slate-400">Files</p>
              <p className="mt-1 font-semibold text-white">
                {storage.usage.file_count} ({storage.usage.total_bytes} B)
              </p>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
