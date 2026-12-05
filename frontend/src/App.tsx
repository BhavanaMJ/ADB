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

type AppSection = "workspace" | "system" | "admin";
type WorkspaceStep = "define" | "sources" | "generate" | "analyze" | "release";

const WORKSPACE_STEPS: Array<{
  id: WorkspaceStep;
  number: number;
  label: string;
  subtitle: string;
  optional?: boolean;
}> = [
  { id: "define", number: 1, label: "Define", subtitle: "Project & specification" },
  { id: "sources", number: 2, label: "Sources", subtitle: "Acquire or import", optional: true },
  { id: "generate", number: 3, label: "Generate", subtitle: "Run dataset workflow" },
  { id: "analyze", number: 4, label: "Analyze & QA", subtitle: "Intelligence & splits" },
  { id: "release", number: 5, label: "Review & Export", subtitle: "Governance & packages" },
];

export function App() {
  const [activeSection, setActiveSection] = useState<AppSection>("workspace");
  const [activeStep, setActiveStep] = useState<WorkspaceStep>("define");
  const [showCreateProject, setShowCreateProject] = useState(false);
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

  const stepIndex = WORKSPACE_STEPS.findIndex((s) => s.id === activeStep);

  function stepBadge(stepId: WorkspaceStep): string {
    if (!selectedProject) return "—";
    switch (stepId) {
      case "define":
        return specifications.length > 0 ? `${specifications.length} spec(s)` : "No specs";
      case "sources":
        return acquiredItems.length > 0 ? `${acquiredItems.length} item(s)` : "Optional";
      case "generate":
        return activeWorkflowDetail?.status
          ? activeWorkflowDetail.status
          : workflows.length > 0
            ? `${workflows.length} run(s)`
            : "Not started";
      case "analyze":
        return workflowQuality?.status ?? "Pending";
      case "release":
        return workflowExports ? `v${workflowExports.export_version} exported` : "Pending";
    }
  }

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="sticky top-0 z-20 border-b border-slate-800/90 bg-slate-900/90 backdrop-blur">
        <div className="mx-auto max-w-7xl px-4 sm:px-6 py-3.5 flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-6 flex-wrap">
            <div>
              <p className="text-[11px] font-semibold uppercase tracking-widest text-indigo-400">
                ADB | Dataset Production Studio
              </p>
              <h1 className="text-lg font-semibold text-white tracking-tight">
                Autonomous Dataset Builder
              </h1>
            </div>

            <nav
              role="tablist"
              aria-label="Primary navigation"
              className="flex items-center gap-1 rounded-lg border border-slate-800 bg-slate-950/70 p-1"
            >
              {(
                [
                  { id: "workspace", label: "Workspace" },
                  { id: "system", label: "System & Providers" },
                  { id: "admin", label: "Admin & Access" },
                ] as const
              ).map((tab) => {
                const isActive = activeSection === tab.id;
                return (
                  <button
                    key={tab.id}
                    type="button"
                    role="tab"
                    aria-selected={isActive}
                    onClick={() => setActiveSection(tab.id)}
                    className={`rounded-md px-3 py-1.5 text-xs font-medium transition ${
                      isActive
                        ? "bg-indigo-600 text-white shadow-sm"
                        : "text-slate-300 hover:bg-slate-800/80 hover:text-white"
                    }`}
                  >
                    {tab.label}
                  </button>
                );
              })}
            </nav>
          </div>

          <div className="flex items-center gap-2.5 text-xs flex-wrap">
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
            <span className="rounded-md border border-slate-700 bg-slate-800/80 px-2.5 py-1 text-slate-200">
              {authUser.username} ({authUser.system_role})
            </span>
            <button
              type="button"
              onClick={() => void handleLogout()}
              className="rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-slate-200 hover:bg-slate-700 transition"
            >
              Sign Out
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl px-4 sm:px-6 py-6">
        {apiError && (
          <div
            role="alert"
            className="mb-6 rounded-xl border border-rose-500/40 bg-rose-500/10 px-4 py-3 text-sm text-rose-200"
          >
            Backend connection notice: {apiError}
          </div>
        )}

        {/* Section 1: Workspace (kept mounted via hidden to preserve state) */}
        <div className={activeSection === "workspace" ? "block" : "hidden"}>
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
            <aside className="lg:col-span-4 xl:col-span-3 space-y-4">
              <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold uppercase tracking-wider text-slate-400">
                    Project Workspace
                  </span>
                  <button
                    type="button"
                    onClick={() => setShowCreateProject((prev) => !prev)}
                    className="rounded-md border border-indigo-500/40 bg-indigo-600/20 px-2.5 py-1 text-xs font-medium text-indigo-200 hover:bg-indigo-600/30 transition"
                  >
                    {showCreateProject ? "Hide Form" : "+ New Project"}
                  </button>
                </div>
                {selectedProject ? (
                  <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs">
                    <div className="text-[11px] text-slate-400">Active Project</div>
                    <div className="font-semibold text-white truncate">
                      {selectedProject.name}
                    </div>
                    <div className="mt-0.5 text-[11px] text-slate-400 font-mono truncate">
                      {selectedProject.slug} · {selectedProject.status}
                    </div>
                  </div>
                ) : (
                  <p className="text-xs text-slate-400">
                    Select or create a project to begin.
                  </p>
                )}
              </div>

              <div className={showCreateProject || projects.length === 0 ? "block" : "hidden"}>
                <CreateProjectForm onCreate={handleCreateProject} />
              </div>

              <ProjectList
                projects={projects}
                selectedId={selectedProject?.id ?? null}
                loading={loadingProjects}
                onSelect={handleSelectProject}
              />
            </aside>

            <section className="lg:col-span-8 xl:col-span-9 space-y-5">
              {selectedProject ? (
                <>
                  {/* Active Project Banner + 5-Step Guided Stepper */}
                  <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 space-y-4">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div>
                        <div className="flex items-center gap-2">
                          <h2 className="text-base font-semibold text-white">
                            {selectedProject.name}
                          </h2>
                          <span className="rounded-full border border-slate-700 bg-slate-800 px-2 py-0.5 text-[11px] text-slate-300">
                            {selectedProject.status}
                          </span>
                          {projectRole && (
                            <span className="rounded-full border border-indigo-500/30 bg-indigo-500/10 px-2 py-0.5 text-[11px] text-indigo-300">
                              Role: {projectRole}
                            </span>
                          )}
                        </div>
                        <p className="mt-0.5 text-xs text-slate-400">
                          Follow the five production stages below. Steps remain freely
                          accessible without triggering background runs.
                        </p>
                      </div>
                      {activeWorkflowDetail && (
                        <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-1.5 text-xs text-slate-300">
                          Latest run:{" "}
                          <span className="font-semibold text-white">
                            {activeWorkflowDetail.status}
                          </span>
                          {activeWorkflowDetail.current_stage
                            ? ` (${activeWorkflowDetail.current_stage})`
                            : ""}
                        </div>
                      )}
                    </div>

                    <div
                      role="tablist"
                      aria-label="Project workflow steps"
                      className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-5 gap-2"
                    >
                      {WORKSPACE_STEPS.map((step) => {
                        const isActive = activeStep === step.id;
                        return (
                          <button
                            key={step.id}
                            type="button"
                            role="tab"
                            aria-selected={isActive}
                            onClick={() => setActiveStep(step.id)}
                            className={`text-left rounded-lg border px-3 py-2.5 transition ${
                              isActive
                                ? "border-indigo-500 bg-indigo-600/15 text-white shadow-sm"
                                : "border-slate-800 bg-slate-950/50 text-slate-300 hover:border-slate-700 hover:bg-slate-900"
                            }`}
                          >
                            <div className="flex items-center justify-between gap-1">
                              <span className="text-[11px] font-semibold uppercase tracking-wider text-indigo-300">
                                Step {step.number}
                              </span>
                              <span className="rounded bg-slate-800/90 px-1.5 py-0.5 text-[10px] text-slate-300">
                                {stepBadge(step.id)}
                              </span>
                            </div>
                            <div className="mt-1 text-xs font-semibold text-white">
                              {step.label}
                            </div>
                            <div className="text-[11px] text-slate-400 truncate">
                              {step.subtitle}
                            </div>
                          </button>
                        );
                      })}
                    </div>
                  </div>

                  {/* Step 1: Define */}
                  <div className={activeStep === "define" ? "space-y-5" : "hidden"}>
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
                    <div className="rounded-xl border border-slate-800 bg-slate-900/50 px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-xs">
                      <div className="text-slate-300">
                        <span className="font-semibold text-white">
                          Pre-Generation Specification Diagnostics:
                        </span>{" "}
                        Check taxonomy, schema, and target-size readiness before starting generation.
                      </div>
                      <button
                        type="button"
                        onClick={() => setActiveStep("analyze")}
                        className="rounded-md border border-indigo-500/40 bg-indigo-600/20 px-3 py-1.5 font-medium text-indigo-200 hover:bg-indigo-600/30 transition"
                      >
                        Open Diagnostics & Intelligence
                      </button>
                    </div>
                  </div>

                  {/* Step 2: Sources (Optional) */}
                  <div className={activeStep === "sources" ? "space-y-5" : "hidden"}>
                    <div className="rounded-xl border border-slate-800 bg-slate-900/50 px-4 py-3 text-xs text-slate-300 flex flex-wrap items-center justify-between gap-2">
                      <span>
                        <span className="font-semibold text-white">Optional Step:</span>{" "}
                        Acquire external sources or import local CSV/JSON/JSONL/Parquet files, or
                        skip directly to generation.
                      </span>
                      <button
                        type="button"
                        onClick={() => setActiveStep("generate")}
                        className="rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-slate-200 hover:bg-slate-700 transition"
                      >
                        Skip to Generate
                      </button>
                    </div>
                    <AcquisitionPanel
                      projectId={selectedProject.id}
                      onHistoryUpdated={() => void loadAcquiredItems(selectedProject.id)}
                    />
                  </div>

                  {/* Step 3: Generate */}
                  <div className={activeStep === "generate" ? "space-y-5" : "hidden"}>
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
                  </div>

                  {/* Step 4: Analyze & QA */}
                  <div className={activeStep === "analyze" ? "space-y-5" : "hidden"}>
                    <IntelligencePanel
                      projectId={selectedProject.id}
                      specifications={specifications}
                      activeWorkflowId={activeWorkflowDetail?.id ?? null}
                      canModify={canModifyIntelligence}
                    />
                    <div className="grid grid-cols-1 xl:grid-cols-2 gap-5">
                      <QualityDashboardPanel
                        quality={workflowQuality}
                        loading={loadingPhase3}
                      />
                      <BenchmarkDashboardPanel
                        benchmark={workflowBenchmark}
                        loading={loadingPhase3}
                      />
                    </div>
                  </div>

                  {/* Step 5: Review, Release & Export */}
                  <div className={activeStep === "release" ? "space-y-5" : "hidden"}>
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
                    <ExportDashboardPanel
                      exportsData={workflowExports}
                      loading={loadingPhase3}
                    />
                    <ArtifactExplorerPanel
                      artifacts={artifacts}
                      loading={loadingPhase3}
                    />
                  </div>

                  {/* Step Footer Navigation */}
                  <div className="flex items-center justify-between pt-2 border-t border-slate-800/80 text-xs">
                    <button
                      type="button"
                      disabled={stepIndex <= 0}
                      onClick={() =>
                        stepIndex > 0 && setActiveStep(WORKSPACE_STEPS[stepIndex - 1].id)
                      }
                      className="rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-slate-200 hover:bg-slate-800 disabled:opacity-40 transition"
                    >
                      Previous Step
                    </button>
                    <span className="text-slate-400">
                      Step {stepIndex + 1} of {WORKSPACE_STEPS.length}:{" "}
                      <span className="text-slate-200 font-medium">
                        {WORKSPACE_STEPS[stepIndex]?.label}
                      </span>
                    </span>
                    <button
                      type="button"
                      disabled={stepIndex >= WORKSPACE_STEPS.length - 1}
                      onClick={() =>
                        stepIndex < WORKSPACE_STEPS.length - 1 &&
                        setActiveStep(WORKSPACE_STEPS[stepIndex + 1].id)
                      }
                      className="rounded-md border border-indigo-500/40 bg-indigo-600/20 px-3 py-1.5 text-indigo-200 hover:bg-indigo-600/30 disabled:opacity-40 transition"
                    >
                      Next Step
                    </button>
                  </div>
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
        </div>

        {/* Section 2: System & Providers */}
        <div className={activeSection === "system" ? "space-y-6" : "hidden"}>
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <h2 className="text-base font-semibold text-white">
              System & Providers
            </h2>
            <p className="mt-1 text-xs text-slate-400">
              Monitor local and cloud LLM providers, registered dataset agents,
              and active project storage usage.
            </p>
          </div>
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 items-start">
            <ProviderStatusPanel
              providers={providers}
              health={providerHealth}
              checking={checkingHealth}
              onRefreshHealth={handleRefreshLLMHealth}
            />
            <AgentRegistryPanel agents={agents} />
          </div>
          {selectedProject ? (
            <StorageInfoPanel storage={storage} loading={loadingStorage} />
          ) : (
            <div className="rounded-xl border border-dashed border-slate-800 bg-slate-900/30 p-6 text-xs text-slate-400">
              Select a project in the Workspace tab to view its storage usage.
            </div>
          )}
        </div>

        {/* Section 3: Admin & Access */}
        <div className={activeSection === "admin" ? "space-y-6" : "hidden"}>
          <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
            <h2 className="text-base font-semibold text-white">
              Admin & Access Control
            </h2>
            <p className="mt-1 text-xs text-slate-400">
              Manage system users (ADMIN) and project memberships (Project Owner
              or ADMIN).
            </p>
          </div>
          <AdminAccessPanel
            currentUser={authUser}
            selectedProjectId={selectedProject?.id ?? null}
          />
        </div>
      </main>
    </div>
  );
}

export default App;
