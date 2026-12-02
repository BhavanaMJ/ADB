import type { Project, ProjectStatus } from "../types/api";

interface ProjectDetailsProps {
  project: Project;
  onUpdateStatus: (projectId: string, status: ProjectStatus) => Promise<void>;
  onArchive: (projectId: string) => Promise<void>;
}

const STATUS_OPTIONS: ProjectStatus[] = [
  "DRAFT",
  "RESEARCHING",
  "ARCHITECTURE_PENDING",
  "READY_FOR_GENERATION",
  "PAUSED",
  "CANCELLED",
];

export function ProjectDetails({
  project,
  onUpdateStatus,
  onArchive,
}: ProjectDetailsProps) {
  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-xs font-mono text-indigo-400">{project.slug}</p>
          <h2 className="mt-1 text-xl font-bold text-white">{project.name}</h2>
          {project.description && (
            <p className="mt-2 text-sm text-slate-300">{project.description}</p>
          )}
        </div>
        <div className="flex items-center gap-2">
          <select
            aria-label="Project Status"
            value={project.status}
            onChange={(e) =>
              void onUpdateStatus(project.id, e.target.value as ProjectStatus)
            }
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-200"
          >
            {STATUS_OPTIONS.map((status) => (
              <option key={status} value={status}>
                {status}
              </option>
            ))}
          </select>
          <button
            type="button"
            onClick={() => void onArchive(project.id)}
            className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-300 hover:bg-amber-500/20"
          >
            Archive
          </button>
        </div>
      </div>

      <dl className="mt-4 grid grid-cols-1 sm:grid-cols-3 gap-3 border-t border-slate-800 pt-4 text-xs">
        <div>
          <dt className="text-slate-400">Category</dt>
          <dd className="mt-0.5 font-medium text-slate-200">{project.category}</dd>
        </div>
        <div>
          <dt className="text-slate-400">Project ID</dt>
          <dd className="mt-0.5 font-mono text-slate-300 truncate">{project.id}</dd>
        </div>
        <div>
          <dt className="text-slate-400">Created</dt>
          <dd className="mt-0.5 text-slate-300">
            {new Date(project.created_at).toLocaleString()}
          </dd>
        </div>
      </dl>
    </section>
  );
}
