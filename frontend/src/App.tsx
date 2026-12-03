import { useCallback, useEffect, useState } from "react";
import { apiClient } from "./api/client";
import { AcquisitionPanel } from "./components/AcquisitionPanel";
import { AdminAccessPanel } from "./components/AdminAccessPanel";
import { AgentRegistryPanel } from "./components/AgentRegistryPanel";
import { ArtifactExplorerPanel } from "./components/ArtifactExplorerPanel";
import { AuthLoginScreen } from "./components/AuthLoginScreen";
import { ForcePasswordChangeScreen } from "./components/ForcePasswordChangeScreen";
import { BenchmarkDashboardPanel } from "./components/BenchmarkDashboardPanel";
import { CreateProjectForm } from "./components/CreateProjectForm";
import { ExportDashboardPanel } from "./components/ExportDashboardPanel";
import { GovernancePanel } from "./components/GovernancePanel";
import { IntelligencePanel } from "./components/IntelligencePanel";
import { ProjectDetails } from "./components/ProjectDetails";
import { ProjectList } from "./components/ProjectList";
import { ProviderStatusPanel } from "./components/ProviderStatusPanel";
import { QualityDashboardPanel } from "./components/QualityDashboardPanel";
import { ReviewStatusPanel } from "./components/ReviewStatusPanel";
import { SpecificationPanel } from "./components/SpecificationPanel";
import { StorageInfoPanel } from "./components/StorageInfoPanel";
import { WorkflowPanel } from "./components/WorkflowPanel";
import type {
  AcquiredSourceItem,
  AgentDescriptor,
  AuthSession,
  AuthUser,
  ChatGPTReviewResult,
  DatasetArtifact,
  DatasetSpecCreateInput,
  DatasetSpecification,
  LLMProviderSummary,
  Project,
  ProjectCreateInput,
  ProjectStatus,
  ProjectStorage,
  ProviderHealth,
  ReviewAcceptanceRequest,
  SystemHealth,
  WorkflowBenchmarkResponse,
  WorkflowExportsResponse,
  WorkflowQualityResponse,
  WorkflowRun,
  WorkflowRunDetail,
} from "./types/api";

export function App() {
  const [authUser, setAuthUser] = useState<AuthUser | null>(null);
  const [authChecking, setAuthChecking] = useState(true);
  const [sessionExpiredMsg, setSessionExpiredMsg] = useState<string | null>(
    null
  );
  const [systemHealth, setSystemHealth] = useState<SystemHealth | null>(null);
  const [apiError, setApiError] = useState<string | null>(null);

  const [projects, setProjects] = useState<Project[]>([]);
  const [loadingProjects, setLoadingProjects] = useState(true);
  const [selectedProject, setSelectedProject] = useState<Project | null>(null);
  const [projectRole, setProjectRole] = useState<string | null>(null);

  const [specifications, setSpecifications] = useState<DatasetSpecification[]>(
    []
  );
  const [loadingSpecs, setLoadingSpecs] = useState(false);

  const [storage, setStorage] = useState<ProjectStorage | null>(null);
  const [loadingStorage, setLoadingStorage] = useState(false);

  const [providers, setProviders] = useState<LLMProviderSummary[]>([]);
  const [providerHealth, setProviderHealth] = useState<ProviderHealth[]>([]);
  const [checkingHealth, setCheckingHealth] = useState(false);

  const [agents, setAgents] = useState<AgentDescriptor[]>([]);
  const [workflows, setWorkflows] = useState<WorkflowRun[]>([]);
  const [loadingWorkflows, setLoadingWorkflows] = useState(false);
  const [activeWorkflowDetail, setActiveWorkflowDetail] =
    useState<WorkflowRunDetail | null>(null);

  const [artifacts, setArtifacts] = useState<DatasetArtifact[]>([]);
  const [loadingPhase3, setLoadingPhase3] = useState(false);
  const [workflowQuality, setWorkflowQuality] =
    useState<WorkflowQualityResponse | null>(null);
  const [workflowBenchmark, setWorkflowBenchmark] =
    useState<WorkflowBenchmarkResponse | null>(null);
  const [workflowExports, setWorkflowExports] =
    useState<WorkflowExportsResponse | null>(null);
  const [acquiredItems, setAcquiredItems] = useState<AcquiredSourceItem[]>([]);

  const loadWorkflowPhase3Data = useCallback(async (workflowRunId: string) => {
    setLoadingPhase3(true);
    try {
      const [qualityData, benchmarkData, exportsData] = await Promise.all([
        apiClient.getWorkflowQuality(workflowRunId),
        apiClient.getWorkflowBenchmark(workflowRunId),
        apiClient.getWorkflowExports(workflowRunId),
      ]);
      setWorkflowQuality(qualityData);
      setWorkflowBenchmark(benchmarkData);
      setWorkflowExports(exportsData);
    } catch {
      setWorkflowQuality(null);
      setWorkflowBenchmark(null);
      setWorkflowExports(null);
    } finally {
      setLoadingPhase3(false);
    }
  }, []);

  const loadProjectContext = useCallback(
    async (projectId: string) => {
      setLoadingSpecs(true);
      setLoadingStorage(true);
      setLoadingWorkflows(true);
      setProjectRole(null);
      try {
        const [specsData, storageData, workflowsData, artifactsData, roleData] =
          await Promise.all([
            apiClient.listSpecifications(projectId),
            apiClient.getProjectStorage(projectId),
            apiClient.listProjectWorkflows(projectId),
            apiClient.listProjectArtifacts(projectId).catch(() => []),
            apiClient.getMyProjectRole(projectId).catch(() => null),
          ]);
        setSpecifications(specsData);
        setStorage(storageData);
        setWorkflows(workflowsData);
        setArtifacts(Array.isArray(artifactsData) ? artifactsData : []);
        setProjectRole(roleData?.role || null);
        if (workflowsData.length > 0) {
          const detail = await apiClient.getWorkflowDetail(workflowsData[0].id);
          setActiveWorkflowDetail(detail);
          await loadWorkflowPhase3Data(workflowsData[0].id);
        } else {
          setActiveWorkflowDetail(null);
          setWorkflowQuality(null);
          setWorkflowBenchmark(null);
          setWorkflowExports(null);
        }
      } catch (err: unknown) {
        setApiError(
          err instanceof Error ? err.message : "Failed to load project details"
        );
      } finally {
        setLoadingSpecs(false);
        setLoadingStorage(false);
        setLoadingWorkflows(false);
      }
    },
    [loadWorkflowPhase3Data]
  );

  const loadInitialData = useCallback(async () => {
    setLoadingProjects(true);
    try {
      const [healthData, projectsData, providersData, agentsData] =
        await Promise.all([
          apiClient.getSystemHealth(),
          apiClient.listProjects(),
          apiClient.listLLMProviders(),
          apiClient.listAgents(),
        ]);
      setSystemHealth(healthData);
      setProjects(projectsData.items);
      setProviders(providersData.providers);
      setAgents(agentsData);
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
    const onUnauthorized = () => {
      setAuthUser(null);
      setSessionExpiredMsg(
        "Your session expired or was revoked. Please sign in again."
      );
    };
    window.addEventListener("adb:unauthorized", onUnauthorized);
    return () => {
      window.removeEventListener("adb:unauthorized", onUnauthorized);
    };
  }, []);

  useEffect(() => {
    let active = true;
    apiClient
      .getMe()
      .then((sess) => {
        if (!active) return;
        setAuthUser(sess.user);
        setSessionExpiredMsg(null);
      })
      .catch(() => {
        if (!active) return;
        setAuthUser(null);
      })
      .finally(() => {
        if (active) setAuthChecking(false);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (authUser && !authUser.must_reset_password) {
      void loadInitialData();
    }
  }, [authUser, loadInitialData]);

  async function handleLogout() {
    await apiClient.logout();
    setAuthUser(null);
    setProjects([]);
    setSelectedProject(null);
  }

  function handleAuthenticated(session: AuthSession) {
    setAuthUser(session.user);
    setSessionExpiredMsg(null);
  }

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

  const loadAcquiredItems = useCallback(async (projectId: string) => {
    try {
      const items = await apiClient.listAcquiredItems(projectId);
      setAcquiredItems(Array.isArray(items) ? items : []);
    } catch {
      setAcquiredItems([]);
    }
  }, []);

  async function handleStartWorkflow(
    specificationId: string,
    acquiredSourceItemIds: string[] = [],
    enableTargetedRegeneration = false
  ) {
    if (!selectedProject) return;
    try {
      const created = await apiClient.startWorkflow(
        selectedProject.id,
        specificationId,
        acquiredSourceItemIds,
        enableTargetedRegeneration
      );
      setWorkflows((prev) => [created, ...prev]);
      const detail = await apiClient.getWorkflowDetail(created.id);
      setActiveWorkflowDetail(detail);
    } catch (err: unknown) {
      setApiError(
        err instanceof Error ? err.message : "Failed to start workflow"
      );
    }
  }

  async function handleSelectWorkflow(workflowRunId: string) {
    const detail = await apiClient.getWorkflowDetail(workflowRunId);
    setActiveWorkflowDetail(detail);
    await loadWorkflowPhase3Data(workflowRunId);
  }

  async function handleRefreshWorkflow(workflowRunId: string) {
    if (!selectedProject) return;
    const [detail, list, artifactsData] = await Promise.all([
      apiClient.getWorkflowDetail(workflowRunId),
      apiClient.listProjectWorkflows(selectedProject.id),
      apiClient.listProjectArtifacts(selectedProject.id).catch(() => []),
    ]);
    setActiveWorkflowDetail(detail);
    setWorkflows(list);
    setArtifacts(artifactsData);
    await loadWorkflowPhase3Data(workflowRunId);
  }

  async function handleImportReviewResult(
    workflowRunId: string,
    payload: ChatGPTReviewResult
  ) {
    await apiClient.importReviewResult(workflowRunId, payload);
    await handleRefreshWorkflow(workflowRunId);
  }

  async function handleAcceptReviewResult(
    workflowRunId: string,
    payload: ReviewAcceptanceRequest
  ) {
    await apiClient.acceptReviewResult(workflowRunId, payload);
    await handleRefreshWorkflow(workflowRunId);
  }

  async function handleSelectExportVersion(version: number) {
    if (!activeWorkflowDetail) return;
    const exportsData = await apiClient.getWorkflowExports(
      activeWorkflowDetail.id,
      version
    );
    setWorkflowExports(exportsData);
  }

  async function handleCancelWorkflow(workflowRunId: string) {
    await apiClient.cancelWorkflow(workflowRunId);
    await handleRefreshWorkflow(workflowRunId);
  }

  async function handleSupplyDecision(
    workflowRunId: string,
    decision: Record<string, unknown>
  ) {
    await apiClient.supplyWorkflowDecision(workflowRunId, decision);
    await handleRefreshWorkflow(workflowRunId);
  }

  if (authChecking) {
    return (
      <div className="min-h-screen bg-slate-950 text-slate-200 flex items-center justify-center text-sm">
        Checking session...
      </div>
    );
  }

  if (!authUser) {
    return (
      <AuthLoginScreen
        expiredMessage={sessionExpiredMsg}
        onAuthenticated={handleAuthenticated}
      />
    );
  }

  if (authUser.must_reset_password) {
    return (
      <ForcePasswordChangeScreen
        username={authUser.username}
        onPasswordChanged={handleAuthenticated}
        onLogout={() => void handleLogout()}
      />
    );
  }

  const canModifyIntelligence =
    authUser.system_role === "ADMIN" ||
    projectRole === "PROJECT_OWNER" ||
    projectRole === "CONTRIBUTOR";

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
            <span className="rounded border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-slate-200">
              {authUser.username} ({authUser.system_role})
            </span>
            <button
              type="button"
              onClick={() => void handleLogout()}
              className="rounded border border-slate-700 bg-slate-800 px-2.5 py-1 text-slate-200 hover:bg-slate-700"
            >
              Sign Out
            </button>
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
            <AgentRegistryPanel agents={agents} />
          </aside>

          <section className="lg:col-span-8 space-y-6">
            <AdminAccessPanel
              currentUser={authUser}
              selectedProjectId={selectedProject?.id ?? null}
            />
            {selectedProject ? (
              <>
                <ProjectDetails
                  project={selectedProject}
                  onUpdateStatus={handleUpdateStatus}
                  onArchive={handleArchiveProject}
                />
                <AcquisitionPanel
                  projectId={selectedProject.id}
                  onHistoryUpdated={() => void loadAcquiredItems(selectedProject.id)}
                />
                <WorkflowPanel
                  specifications={specifications}
                  workflows={workflows}
                  activeDetail={activeWorkflowDetail}
                  loading={loadingWorkflows}
                  acquiredItems={acquiredItems}
                  canModify={canModifyIntelligence}
                  onStartWorkflow={handleStartWorkflow}
                  onSelectWorkflow={handleSelectWorkflow}
                  onRefreshWorkflow={handleRefreshWorkflow}
                  onCancelWorkflow={handleCancelWorkflow}
                  onSupplyDecision={handleSupplyDecision}
                />
                <QualityDashboardPanel
                  quality={workflowQuality}
                  loading={loadingPhase3}
                />
                <BenchmarkDashboardPanel
                  benchmark={workflowBenchmark}
                  loading={loadingPhase3}
                />
                <ExportDashboardPanel
                  exportsData={workflowExports}
                  loading={loadingPhase3}
                />
                <ReviewStatusPanel
                  exportsData={workflowExports}
                  workflowRunId={activeWorkflowDetail?.id ?? null}
                  onSelectExportVersion={handleSelectExportVersion}
                  onImportReviewResult={handleImportReviewResult}
                  onAcceptReviewResult={handleAcceptReviewResult}
                />
                <GovernancePanel
                  projectId={selectedProject.id}
                  workflows={workflows}
                  activeWorkflowId={activeWorkflowDetail?.id ?? null}
                />
                <IntelligencePanel
                  projectId={selectedProject.id}
                  specifications={specifications}
                  activeWorkflowId={activeWorkflowDetail?.id ?? null}
                  canModify={canModifyIntelligence}
                />
                <ArtifactExplorerPanel
                  artifacts={artifacts}
                  loading={loadingPhase3}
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
