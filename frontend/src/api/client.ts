import type {
  AgentDescriptor,
  ChatGPTReviewResult,
  DatasetArtifact,
  DatasetSpecCreateInput,
  DatasetSpecification,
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
} from "../types/api";

const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL ?? "http://127.0.0.1:8000";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    ...init,
  });

  if (!response.ok) {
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
    acquiredSourceItemIds: string[] = []
  ): Promise<WorkflowRun> {
    return request<WorkflowRun>(`/api/v1/projects/${projectId}/workflows`, {
      method: "POST",
      body: JSON.stringify({
        specification_id: specificationId,
        acquired_source_item_ids: acquiredSourceItemIds,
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
};
