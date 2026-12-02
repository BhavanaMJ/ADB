import { useCallback, useEffect, useState } from "react";
import { apiClient } from "./api/client";
import { CreateProjectForm } from "./components/CreateProjectForm";
import { ProjectDetails } from "./components/ProjectDetails";
import { ProjectList } from "./components/ProjectList";
import { ProviderStatusPanel } from "./components/ProviderStatusPanel";
import { SpecificationPanel } from "./components/SpecificationPanel";
import { StorageInfoPanel } from "./components/StorageInfoPanel";
import type {
  DatasetSpecCreateInput,
  DatasetSpecification,
  LLMProviderSummary,
  Project,
  ProjectCreateInput,
  ProjectStatus,
  ProjectStorage,
  ProviderHealth,
  SystemHealth,
} from "./types/api";

export function App() {
  const [systemHealth, setSystemHealth] = useState<SystemHealth | null>(null);
  const [apiError, setApiError] = useState<string | null>(null);

  const [projects, setProjects] = useState<Project[]>([]);
  const [loadingProjects, setLoadingProjects] = useState(true);
  const [selectedProject, setSelectedProject] = useState<Project | null>(null);

  const [specifications, setSpecifications] = useState<DatasetSpecification[]>(
    []
  );
  const [loadingSpecs, setLoadingSpecs] = useState(false);

  const [storage, setStorage] = useState<ProjectStorage | null>(null);
  const [loadingStorage, setLoadingStorage] = useState(false);

  const [providers, setProviders] = useState<LLMProviderSummary[]>([]);
  const [providerHealth, setProviderHealth] = useState<ProviderHealth[]>([]);
  const [checkingHealth, setCheckingHealth] = useState(false);

  const loadProjectContext = useCallback(async (projectId: string) => {
    setLoadingSpecs(true);
    setLoadingStorage(true);
    try {
      const [specsData, storageData] = await Promise.all([
        apiClient.listSpecifications(projectId),
        apiClient.getProjectStorage(projectId),
      ]);
      setSpecifications(specsData);
      setStorage(storageData);
    } catch (err: unknown) {
      setApiError(
        err instanceof Error ? err.message : "Failed to load project details"
      );
    } finally {
      setLoadingSpecs(false);
      setLoadingStorage(false);
    }
  }, []);

  const loadInitialData = useCallback(async () => {
    setLoadingProjects(true);
    try {
      const [healthData, projectsData, providersData] = await Promise.all([
        apiClient.getSystemHealth(),
        apiClient.listProjects(),
        apiClient.listLLMProviders(),
      ]);
      setSystemHealth(healthData);
      setProjects(projectsData.items);
      setProviders(providersData.providers);
      setApiError(null);

      if (projectsData.items.length > 0) {
        const first = projectsData.items[0];
        setSelectedProject(first);
        await loadProjectContext(first.id);
      } else {
        setSelectedProject(null);
        setSpecifications([]);
        setStorage(null);
      }
    } catch (err: unknown) {
      setApiError(err instanceof Error ? err.message : "Backend unreachable");
    } finally {
      setLoadingProjects(false);
    }
  }, [loadProjectContext]);

  useEffect(() => {
    void loadInitialData();
  }, [loadInitialData]);

  async function handleCreateProject(input: ProjectCreateInput) {
    const created = await apiClient.createProject(input);
    setProjects((prev) => [created, ...prev]);
    setSelectedProject(created);
    await loadProjectContext(created.id);
  }

  async function handleSelectProject(project: Project) {
    setSelectedProject(project);
    await loadProjectContext(project.id);
  }

  async function handleUpdateStatus(projectId: string, status: ProjectStatus) {
    const updated = await apiClient.updateProjectStatus(projectId, status);
    setProjects((prev) => prev.map((p) => (p.id === projectId ? updated : p)));
    setSelectedProject(updated);
  }

  async function handleArchiveProject(projectId: string) {
    await apiClient.deleteProject(projectId, true);
    const remaining = projects.filter((p) => p.id !== projectId);
    setProjects(remaining);
    if (remaining.length > 0) {
      setSelectedProject(remaining[0]);
      await loadProjectContext(remaining[0].id);
    } else {
      setSelectedProject(null);
      setSpecifications([]);
      setStorage(null);
    }
  }

  async function handleCreateSpec(input: DatasetSpecCreateInput) {
    if (!selectedProject) return;
    const created = await apiClient.createSpecification(
      selectedProject.id,
      input
    );
    setSpecifications((prev) => [created, ...prev]);
  }

  async function handleRefreshLLMHealth() {
    setCheckingHealth(true);
    try {
      const result = await apiClient.checkLLMHealth();
      setProviderHealth(result.providers);
    } catch (err: unknown) {
      setApiError(
        err instanceof Error ? err.message : "Failed to check LLM health"
      );
    } finally {
      setCheckingHealth(false);
    }
  }

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="border-b border-slate-800 bg-slate-900/60">
        <div className="mx-auto max-w-7xl px-6 py-4 flex flex-wrap items-center justify-between gap-4">
          <div>
            <p className="text-xs font-semibold uppercase tracking-widest text-indigo-400">
              ADB · Phase 1 Infrastructure
            </p>
            <h1 className="text-xl font-bold text-white">
              Autonomous Dataset Builder
            </h1>
          </div>
          <div className="flex items-center gap-3 text-xs">
            {systemHealth ? (
              <span className="inline-flex items-center gap-2 rounded-full border border-emerald-500/30 bg-emerald-500/10 px-3 py-1 text-emerald-300">
                <span className="h-2 w-2 rounded-full bg-emerald-400" />
                API {systemHealth.status} · DB{" "}
                {systemHealth.database_ok ? "OK" : "ERR"} · Storage{" "}
                {systemHealth.storage_ok ? "OK" : "ERR"}
              </span>
            ) : (
              <span className="inline-flex items-center gap-2 rounded-full border border-amber-500/30 bg-amber-500/10 px-3 py-1 text-amber-300">
                <span className="h-2 w-2 rounded-full bg-amber-400" />
                {apiError ? `Offline (${apiError})` : "Connecting..."}
              </span>
            )}
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl px-6 py-6">
        {apiError && (
          <div
            role="alert"
            className="mb-6 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-sm text-rose-200"
          >
            Backend connection notice: {apiError}
          </div>
        )}

        <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
          <aside className="lg:col-span-4 space-y-6">
            <CreateProjectForm onCreate={handleCreateProject} />
            <ProjectList
              projects={projects}
              selectedId={selectedProject?.id ?? null}
              loading={loadingProjects}
              onSelect={handleSelectProject}
            />
            <ProviderStatusPanel
              providers={providers}
              health={providerHealth}
              checking={checkingHealth}
              onRefreshHealth={handleRefreshLLMHealth}
            />
          </aside>

          <section className="lg:col-span-8 space-y-6">
            {selectedProject ? (
              <>
                <ProjectDetails
                  project={selectedProject}
                  onUpdateStatus={handleUpdateStatus}
                  onArchive={handleArchiveProject}
                />
                <SpecificationPanel
                  specifications={specifications}
                  loading={loadingSpecs}
                  onCreateSpec={handleCreateSpec}
                />
                <StorageInfoPanel storage={storage} loading={loadingStorage} />
              </>
            ) : (
              <div className="rounded-xl border border-dashed border-slate-800 bg-slate-900/30 p-12 text-center">
                <h2 className="text-base font-semibold text-white">
                  No Project Selected
                </h2>
                <p className="mt-2 text-sm text-slate-400">
                  Create a new project or select an existing project from the
                  left panel to inspect its workspace and specifications.
                </p>
              </div>
            )}
          </section>
        </div>
      </main>
    </div>
  );
}

export default App;
