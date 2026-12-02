import type {
  DatasetSpecCreateInput,
  DatasetSpecification,
  LLMProviderSummary,
  PaginatedProjects,
  Project,
  ProjectCreateInput,
  ProjectStatus,
  ProjectStorage,
  ProviderHealth,
  SystemHealth,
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
};
