import type { Project } from "../types/api";

interface ProjectListProps {
  projects: Project[];
  selectedId: string | null;
  loading: boolean;
  onSelect: (project: Project) => void;
}

export function ProjectList({
  projects,
  selectedId,
  loading,
  onSelect,
}: ProjectListProps) {
  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
          Projects ({projects.length})
        </h2>
      </div>

      {loading ? (
        <p className="mt-4 text-sm text-slate-400">Loading projects...</p>
      ) : projects.length === 0 ? (
        <p className="mt-4 text-sm text-slate-400">
          No projects yet. Create one to initialize a dataset workspace.
        </p>
      ) : (
        <ul className="mt-3 space-y-2">
          {projects.map((project) => {
            const active = project.id === selectedId;
            return (
              <li key={project.id}>
                <button
                  type="button"
                  onClick={() => onSelect(project)}
                  className={`w-full rounded-lg border p-3 text-left transition ${
                    active
                      ? "border-indigo-500 bg-indigo-500/10"
                      : "border-slate-800 bg-slate-950/60 hover:border-slate-700"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium text-sm text-white truncate">
                      {project.name}
                    </span>
                    <span className="rounded bg-slate-800 px-2 py-0.5 text-[11px] font-medium text-slate-300">
                      {project.status}
                    </span>
                  </div>
                  <p className="mt-1 text-xs text-slate-400 truncate">
                    {project.category} · {project.slug}
                  </p>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
