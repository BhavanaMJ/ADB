import type {
  AgentDescriptor,
  ChatGPTReviewResult,
  DatasetArtifact,
  DatasetIntelligenceReport,
  DatasetSpecCreateInput,
  DatasetSpecification,
  RegenerationOutcome,
  SpecDiagnosticReport,
  ImportedReviewEnvelope,
  LLMProviderSummary,
  PaginatedProjects,
  Project,
  ProjectCreateInput,
  ProjectStatus,
  ProjectStorage,
  ProviderHealth,
  ReviewAcceptanceRecord,
  ReviewAcceptanceRequest,
  SystemHealth,
  WorkflowBenchmarkResponse,
  WorkflowExportsResponse,
  WorkflowQualityResponse,
  WorkflowRun,
  WorkflowRunDetail,
  ProviderDescriptor,
  SourceSearchResult,
  AcquisitionRunSummary,
  AcquisitionRunDetail,
  AcquiredSourceItem,
  ProvenanceRecord,
  LocalImportReport,
  IntendedUse,
  QualityDecisionValue,
  RightsDecisionValue,
  ReviewCase,
  VerifiedEvidenceBundle,
  GateEvaluationResponse,
  ReleaseRecord,
  AuditEventEntry,
  AuthSession,
  AuthUser,
  ProjectMembership,
  ProjectRole,
  SystemRole,
} from "../types/api";

const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL ?? "http://127.0.0.1:8000";

let memoryCsrfToken: string | null = null;

function readCsrfToken(): string | null {
  if (typeof document !== "undefined" && document.cookie) {
    for (const part of document.cookie.split(";")) {
      const [k, ...rest] = part.trim().split("=");
      if (k === "adb_csrf" && rest.length > 0) {
        return decodeURIComponent(rest.join("="));
      }
    }
  }
  return memoryCsrfToken;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method ?? "GET").toUpperCase();
  const isMutation = !["GET", "HEAD", "OPTIONS"].includes(method);
  const csrf = isMutation ? readCsrfToken() : null;

  const response = await fetch(`${API_BASE_URL}${path}`, {
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(csrf ? { "X-CSRF-Token": csrf } : {}),
      ...(init?.headers ?? {}),
    },
    ...init,
  });

  if (!response.ok) {
    if (response.status === 401 && !path.startsWith("/api/v1/auth/login")) {
      memoryCsrfToken = null;
      if (typeof window !== "undefined") {
        window.dispatchEvent(new CustomEvent("adb:unauthorized"));
      }
    }
    let detail = `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: string };
      if (body.detail) {
        detail = body.detail;
      }
    } catch {
      // ignore non-JSON error body
    }
    throw new Error(detail);
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export const apiClient = {
  getSystemHealth(): Promise<SystemHealth> {
    return request<SystemHealth>("/api/v1/system/health");
  },

  listProjects(page = 1, pageSize = 20): Promise<PaginatedProjects> {
    return request<PaginatedProjects>(
      `/api/v1/projects?page=${page}&page_size=${pageSize}`
    );
  },

  createProject(payload: ProjectCreateInput): Promise<Project> {
    return request<Project>("/api/v1/projects", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateProjectStatus(
    projectId: string,
    status: ProjectStatus
  ): Promise<Project> {
    return request<Project>(`/api/v1/projects/${projectId}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    });
  },

  deleteProject(projectId: string, archive = true): Promise<void> {
    const query = archive ? "archive=true" : "confirm=true";
    return request<void>(`/api/v1/projects/${projectId}?${query}`, {
      method: "DELETE",
    });
  },

  listSpecifications(projectId: string): Promise<DatasetSpecification[]> {
    return request<DatasetSpecification[]>(
      `/api/v1/projects/${projectId}/specifications`
    );
  },

  createSpecification(
    projectId: string,
    payload: DatasetSpecCreateInput
  ): Promise<DatasetSpecification> {
    return request<DatasetSpecification>(
      `/api/v1/projects/${projectId}/specifications`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  getProjectStorage(projectId: string): Promise<ProjectStorage> {
    return request<ProjectStorage>(`/api/v1/projects/${projectId}/storage`);
  },

  listLLMProviders(): Promise<{ providers: LLMProviderSummary[] }> {
    return request<{ providers: LLMProviderSummary[] }>("/api/v1/llm/providers");
  },

  checkLLMHealth(): Promise<{ providers: ProviderHealth[] }> {
    return request<{ providers: ProviderHealth[] }>("/api/v1/llm/health", {
      method: "POST",
    });
  },

  listAgents(): Promise<AgentDescriptor[]> {
    return request<AgentDescriptor[]>("/api/v1/agents");
  },

  listProjectWorkflows(projectId: string): Promise<WorkflowRun[]> {
    return request<WorkflowRun[]>(`/api/v1/projects/${projectId}/workflows`);
  },

  startWorkflow(
    projectId: string,
    specificationId: string,
    acquiredSourceItemIds: string[] = [],
    enableTargetedRegeneration = false
  ): Promise<WorkflowRun> {
    return request<WorkflowRun>(`/api/v1/projects/${projectId}/workflows`, {
      method: "POST",
      body: JSON.stringify({
        specification_id: specificationId,
        acquired_source_item_ids: acquiredSourceItemIds,
        enable_targeted_regeneration: enableTargetedRegeneration,
      }),
    });
  },

  getWorkflowDetail(workflowRunId: string): Promise<WorkflowRunDetail> {
    return request<WorkflowRunDetail>(`/api/v1/workflows/${workflowRunId}`);
  },

  cancelWorkflow(workflowRunId: string): Promise<WorkflowRun> {
    return request<WorkflowRun>(`/api/v1/workflows/${workflowRunId}/cancel`, {
      method: "POST",
    });
  },

  supplyWorkflowDecision(
    workflowRunId: string,
    decision: Record<string, unknown>
  ): Promise<WorkflowRun> {
    return request<WorkflowRun>(`/api/v1/workflows/${workflowRunId}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    });
  },

  listProjectArtifacts(projectId: string): Promise<DatasetArtifact[]> {
    return request<DatasetArtifact[]>(`/api/v1/projects/${projectId}/artifacts`);
  },

  getArtifactDownloadUrl(artifactId: string): string {
    return `${API_BASE_URL}/api/v1/artifacts/${artifactId}/download`;
  },

  getWorkflowQuality(workflowRunId: string): Promise<WorkflowQualityResponse> {
    return request<WorkflowQualityResponse>(
      `/api/v1/workflows/${workflowRunId}/quality`
    );
  },

  getWorkflowBenchmark(
    workflowRunId: string
  ): Promise<WorkflowBenchmarkResponse> {
    return request<WorkflowBenchmarkResponse>(
      `/api/v1/workflows/${workflowRunId}/benchmark`
    );
  },

  getWorkflowExports(
    workflowRunId: string,
    exportVersion?: number
  ): Promise<WorkflowExportsResponse> {
    const query =
      exportVersion !== undefined ? `?export_version=${exportVersion}` : "";
    return request<WorkflowExportsResponse>(
      `/api/v1/workflows/${workflowRunId}/exports${query}`
    );
  },

  importReviewResult(
    workflowRunId: string,
    payload: ChatGPTReviewResult
  ): Promise<ImportedReviewEnvelope> {
    return request<ImportedReviewEnvelope>(
      `/api/v1/workflows/${workflowRunId}/review-result`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  acceptReviewResult(
    workflowRunId: string,
    payload: ReviewAcceptanceRequest
  ): Promise<ReviewAcceptanceRecord> {
    return request<ReviewAcceptanceRecord>(
      `/api/v1/workflows/${workflowRunId}/review-accept`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  listAcquisitionProviders(): Promise<ProviderDescriptor[]> {
    return request<ProviderDescriptor[]>("/api/v1/acquisition/providers");
  },

  searchAcquisitionSources(
    projectId: string,
    payload: {
      provider: string;
      query: string;
      media_type?: string;
      license_filter?: string;
      page?: number;
      page_size?: number;
    }
  ): Promise<SourceSearchResult> {
    return request<SourceSearchResult>(
      `/api/v1/projects/${projectId}/acquisition/search`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  acquireSelectedSources(
    projectId: string,
    payload: {
      provider: string;
      search_id: string;
      selected_provider_item_ids: string[];
    }
  ): Promise<AcquisitionRunDetail> {
    return request<AcquisitionRunDetail>(
      `/api/v1/projects/${projectId}/acquisition/runs`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  listAcquisitionRuns(projectId: string): Promise<AcquisitionRunSummary[]> {
    return request<AcquisitionRunSummary[]>(
      `/api/v1/projects/${projectId}/acquisition/runs`
    );
  },

  listAcquiredItems(projectId: string): Promise<AcquiredSourceItem[]> {
    return request<AcquiredSourceItem[]>(
      `/api/v1/projects/${projectId}/acquisition/items`
    );
  },

  getItemProvenance(
    projectId: string,
    itemId: string
  ): Promise<ProvenanceRecord> {
    return request<ProvenanceRecord>(
      `/api/v1/projects/${projectId}/acquisition/items/${itemId}/provenance`
    );
  },

  importLocalDataset(
    projectId: string,
    payload: {
      filename: string;
      content_base64: string;
      confirm_overwrite?: boolean;
    }
  ): Promise<LocalImportReport> {
    return request<LocalImportReport>(
      `/api/v1/projects/${projectId}/acquisition/import`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  createReviewCase(payload: {
    project_id: string;
    workflow_run_id: string;
    export_version: number;
    intended_use: IntendedUse;
    operator_id: string;
    assigned_reviewer?: string;
    force_new_cycle?: boolean;
  }): Promise<ReviewCase> {
    return request<ReviewCase>("/api/v1/reviews", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  listReviewCases(params?: {
    project_id?: string;
    workflow_run_id?: string;
    review_status?: string;
  }): Promise<ReviewCase[]> {
    const qs = new URLSearchParams();
    if (params?.project_id) qs.set("project_id", params.project_id);
    if (params?.workflow_run_id) qs.set("workflow_run_id", params.workflow_run_id);
    if (params?.review_status) qs.set("review_status", params.review_status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<ReviewCase[]>(`/api/v1/reviews${suffix}`);
  },

  getReviewEvidence(reviewId: string): Promise<VerifiedEvidenceBundle> {
    return request<VerifiedEvidenceBundle>(`/api/v1/reviews/${reviewId}/evidence`);
  },

  recordQualityDecision(
    reviewId: string,
    payload: {
      operator_id: string;
      decision: QualityDecisionValue;
      rationale: string;
      evidence_references?: string[];
    }
  ): Promise<ReviewCase> {
    return request<ReviewCase>(`/api/v1/reviews/${reviewId}/quality-decision`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  recordRightsDecisions(
    reviewId: string,
    payload: {
      operator_id: string;
      decisions: Array<{
        acquired_source_item_id: string;
        commercial_use_decision: RightsDecisionValue;
        redistribution_decision: RightsDecisionValue;
        attribution_requirements?: string | null;
        rationale: string;
      }>;
    }
  ): Promise<ReviewCase> {
    return request<ReviewCase>(`/api/v1/reviews/${reviewId}/rights-decisions`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  recordChatGPTFindingDisposition(
    reviewId: string,
    payload: {
      operator_id: string;
      finding_index: number;
      disposition: "accepted" | "rejected" | "changes_requested";
      rationale: string;
    }
  ): Promise<ReviewCase> {
    return request<ReviewCase>(`/api/v1/reviews/${reviewId}/chatgpt-dispositions`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  evaluateReleaseGates(reviewId: string): Promise<GateEvaluationResponse> {
    return request<GateEvaluationResponse>(`/api/v1/reviews/${reviewId}/gates`);
  },

  approveRelease(
    reviewId: string,
    payload: {
      operator_id: string;
      rationale: string;
      confirm_legal_disclaimer_acknowledged?: boolean;
    }
  ): Promise<ReleaseRecord> {
    return request<ReleaseRecord>(`/api/v1/reviews/${reviewId}/release-approval`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  listReleases(params?: {
    project_id?: string;
    workflow_run_id?: string;
  }): Promise<ReleaseRecord[]> {
    const qs = new URLSearchParams();
    if (params?.project_id) qs.set("project_id", params.project_id);
    if (params?.workflow_run_id) qs.set("workflow_run_id", params.workflow_run_id);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<ReleaseRecord[]>(`/api/v1/releases${suffix}`);
  },

  withdrawRelease(
    releaseId: string,
    payload: { operator_id: string; reason: string }
  ): Promise<ReleaseRecord> {
    return request<ReleaseRecord>(`/api/v1/releases/${releaseId}/withdraw`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  getReviewAuditHistory(reviewId: string): Promise<AuditEventEntry[]> {
    return request<AuditEventEntry[]>(`/api/v1/reviews/${reviewId}/audit`);
  },

  async login(identifier: string, password: string): Promise<AuthSession> {
    const sess = await request<AuthSession>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify({ identifier, password }),
    });
    memoryCsrfToken = sess.csrf_token;
    return sess;
  },

  async logout(): Promise<void> {
    try {
      await request<void>("/api/v1/auth/logout", { method: "POST" });
    } finally {
      memoryCsrfToken = null;
    }
  },

  async getMe(): Promise<AuthSession> {
    const sess = await request<AuthSession>("/api/v1/auth/me");
    if (sess.csrf_token) {
      memoryCsrfToken = sess.csrf_token;
    }
    return sess;
  },

  async changePassword(
    currentPassword: string,
    newPassword: string
  ): Promise<AuthSession> {
    const sess = await request<AuthSession>("/api/v1/auth/change-password", {
      method: "POST",
      body: JSON.stringify({
        current_password: currentPassword,
        new_password: newPassword,
      }),
    });
    if (sess.csrf_token) {
      memoryCsrfToken = sess.csrf_token;
    }
    return sess;
  },

  listUsers(): Promise<AuthUser[]> {
    return request<AuthUser[]>("/api/v1/auth/users");
  },

  createUser(payload: {
    username: string;
    email: string;
    display_name?: string;
    password: string;
    system_role: SystemRole;
  }): Promise<AuthUser> {
    return request<AuthUser>("/api/v1/auth/users", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  resetUserPassword(
    userId: string,
    payload: { new_password: string; must_reset_password?: boolean }
  ): Promise<AuthUser> {
    return request<AuthUser>(`/api/v1/auth/users/${userId}/reset-password`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  updateUserStatus(
    userId: string,
    payload: { is_active?: boolean; system_role?: SystemRole }
  ): Promise<AuthUser> {
    return request<AuthUser>(`/api/v1/auth/users/${userId}/status`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
  },

  getMyProjectRole(projectId: string): Promise<{ role: string }> {
    return request<{ role: string }>(
      `/api/v1/projects/${projectId}/my-role`
    );
  },

  listProjectMemberships(projectId: string): Promise<ProjectMembership[]> {
    return request<ProjectMembership[]>(
      `/api/v1/projects/${projectId}/memberships`
    );
  },

  assignProjectMembership(
    projectId: string,
    payload: { user_id: string; role: ProjectRole }
  ): Promise<ProjectMembership> {
    return request<ProjectMembership>(
      `/api/v1/projects/${projectId}/memberships`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  removeProjectMembership(projectId: string, userId: string): Promise<void> {
    return request<void>(
      `/api/v1/projects/${projectId}/memberships/${userId}`,
      {
        method: "DELETE",
      }
    );
  },

  runSpecDiagnostics(
    projectId: string,
    specificationId: string
  ): Promise<SpecDiagnosticReport> {
    return request<SpecDiagnosticReport>(
      `/api/v1/projects/${projectId}/intelligence/spec-diagnostics`,
      {
        method: "POST",
        body: JSON.stringify({ specification_id: specificationId }),
      }
    );
  },

  analyzeDatasetIntelligence(
    projectId: string,
    payload: {
      specification_id: string;
      workflow_run_id?: string;
      dataset_artifact_id?: string;
      near_duplicate_enabled?: boolean;
      near_duplicate_threshold?: number;
    }
  ): Promise<DatasetIntelligenceReport> {
    return request<DatasetIntelligenceReport>(
      `/api/v1/projects/${projectId}/intelligence/analyze`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  listIntelligenceReports(
    projectId: string
  ): Promise<DatasetIntelligenceReport[]> {
    return request<DatasetIntelligenceReport[]>(
      `/api/v1/projects/${projectId}/intelligence/reports`
    );
  },

  regenerateDeficientRecords(
    projectId: string,
    payload: {
      specification_id: string;
      workflow_run_id?: string;
      dataset_artifact_id?: string;
      target_categories: string[];
      reason: string;
      records_per_category?: number;
      max_attempts?: number;
    }
  ): Promise<RegenerationOutcome> {
    return request<RegenerationOutcome>(
      `/api/v1/projects/${projectId}/intelligence/regenerate`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },
};
