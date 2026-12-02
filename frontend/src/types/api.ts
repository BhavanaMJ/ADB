export type ProjectStatus =
  | "DRAFT"
  | "RESEARCHING"
  | "ARCHITECTURE_PENDING"
  | "READY_FOR_GENERATION"
  | "GENERATING"
  | "VALIDATING"
  | "BENCHMARKING"
  | "AUDITING"
  | "PACKAGING"
  | "CHATGPT_REVIEW_PENDING"
  | "HUMAN_RELEASE_APPROVAL"
  | "RELEASED"
  | "PAUSED"
  | "FAILED"
  | "REJECTED"
  | "CANCELLED";

export interface SystemHealth {
  status: string;
  service: string;
  version: string;
  environment: string;
  database_ok: boolean;
  storage_ok: boolean;
  timestamp: string;
}

export interface Project {
  id: string;
  name: string;
  slug: string;
  description: string | null;
  category: string;
  status: ProjectStatus;
  storage_path: string;
  created_at: string;
  updated_at: string;
}

export interface PaginatedProjects {
  items: Project[];
  total: number;
  page: number;
  page_size: number;
}

export interface ProjectCreateInput {
  name: string;
  description?: string;
  category: string;
}

export interface DatasetSpecification {
  id: string;
  project_id: string;
  version: number;
  dataset_name: string;
  dataset_type: string;
  description: string;
  target_size: number | null;
  schema_definition: Record<string, unknown>;
  taxonomy: Record<string, unknown>;
  language_requirements: Record<string, unknown>;
  quality_requirements: Record<string, unknown>;
  generation_configuration: Record<string, unknown>;
  acceptance_criteria: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface DatasetSpecCreateInput {
  dataset_name: string;
  dataset_type: string;
  description: string;
  target_size?: number;
  schema_definition?: Record<string, unknown>;
}

export interface StorageUsage {
  project_slug: string;
  workspace_path: string;
  exists: boolean;
  total_bytes: number;
  file_count: number;
  directory_count: number;
}

export interface FileMetadata {
  relative_path: string;
  size_bytes: number;
  sha256: string;
  modified_at: string;
}

export interface ProjectStorage {
  usage: StorageUsage;
  files: FileMetadata[];
}

export interface LLMProviderSummary {
  provider: string;
  configured: boolean;
  base_url: string;
  default_model: string;
  paid_api_enabled: boolean;
  free_only: boolean;
}

export interface ProviderHealth {
  provider: string;
  available: boolean;
  status: "healthy" | "degraded" | "unavailable" | "unconfigured";
  latency_ms: number | null;
  message: string;
  checked_at: string;
}
