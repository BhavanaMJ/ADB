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

export interface AgentDescriptor {
  agent_name: string;
  description: string;
  uses_llm: boolean;
  prompt_version: string | null;
  capabilities: string[];
}

export type WorkflowStatus =
  | "pending"
  | "running"
  | "waiting_for_input"
  | "completed"
  | "completed_with_warnings"
  | "failed"
  | "cancelled";

export interface AgentRun {
  id: string;
  workflow_run_id: string;
  agent_name: string;
  stage_order: number;
  attempt: number;
  status: string;
  warnings: string[];
  errors: string[];
  model_provider: string | null;
  model_name: string | null;
  prompt_version: string | null;
  duration_ms: number;
  started_at: string | null;
  completed_at: string | null;
}

export interface WorkflowEvent {
  id: string;
  event_type: string;
  stage: string | null;
  message: string;
  created_at: string;
}

export interface WorkflowRun {
  id: string;
  project_id: string;
  specification_id: string;
  status: WorkflowStatus;
  current_stage: string | null;
  revision_count: number;
  max_revisions: number;
  enable_targeted_regeneration?: boolean;
  cancellation_requested: boolean;
  clarification_request: Record<string, unknown> | null;
  warnings: string[];
  errors: string[];
  output_summary: Record<string, unknown>;
  started_at: string | null;
  completed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkflowRunDetail extends WorkflowRun {
  agent_runs: AgentRun[];
  events: WorkflowEvent[];
}

export type ArtifactType =
  | "generation"
  | "quality"
  | "benchmark"
  | "packaging"
  | "chatgpt_review"
  | "release";

export interface DatasetArtifact {
  id: string;
  project_id: string;
  workflow_run_id: string;
  artifact_type: ArtifactType;
  artifact_format: string;
  relative_path: string;
  filename: string;
  mime_type: string;
  file_size: number;
  sha256_checksum: string;
  record_count: number | null;
  summary_metadata: Record<string, unknown>;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface ValidationFinding {
  rule_id: string;
  severity: "error" | "warning" | "info";
  record_id: string | null;
  field: string | null;
  message: string;
  recommended_correction: string;
  blocking: boolean;
}

export interface ValidationReport {
  workflow_id: string;
  project_id: string;
  dataset_name: string;
  schema_id: string;
  schema_version: string;
  validation_timestamp: string;
  total_records: number;
  valid_records: number;
  invalid_records: number;
  warning_count: number;
  error_count: number;
  info_count: number;
  duplicate_record_ids: string[];
  passed: boolean;
  status: "passed" | "passed_with_warnings" | "failed" | "blocked";
  findings: ValidationFinding[];
  summary_by_severity: Record<string, number>;
  provenance_summary: Record<string, unknown>;
}

export interface DeduplicationReport {
  metrics: {
    input_record_count: number;
    unique_record_count: number;
    exact_duplicate_count: number;
    normalized_duplicate_count: number;
    near_duplicate_candidate_count: number;
    rejected_duplicate_count: number;
    accepted_record_count: number;
    duplicate_percentage: number;
    detection_method_counts: Record<string, number>;
  };
}

export interface WorkflowQualityResponse {
  workflow_run_id: string;
  project_id: string;
  status: string;
  validation_report: ValidationReport | null;
  deduplication_report: DeduplicationReport | null;
}

export interface QualityMetric {
  name: string;
  value: number | null;
  scale: string;
  unit: string;
  formula: string;
  interpretation: string;
  supported: boolean;
  status: string;
  missing_prerequisites: string[];
}

export interface FieldProfile {
  field_name: string;
  missing_count: number;
  empty_count: number;
  type_distribution: Record<string, number>;
  min_string_length: number | null;
  max_string_length: number | null;
  avg_string_length: number | null;
  avg_word_count: number | null;
}

export interface DatasetProfile {
  total_records: number;
  unique_records: number;
  duplicate_records: number;
  dataset_size_bytes: number;
  schema_validity_percentage: number;
  origin_distribution: Record<string, number>;
  category_distribution: Record<string, number>;
  label_distribution: Record<string, number>;
  class_imbalance_ratio: number | null;
  field_profiles: FieldProfile[];
  split_counts: Record<string, number>;
}

export interface LeakageFinding {
  leakage_type: string;
  severity: string;
  splits_involved: string[];
  affected_record_ids: string[];
  count: number;
  description: string;
}

export interface BenchmarkReport {
  workflow_id: string;
  dataset_name: string;
  dataset_type: string;
  schema_id: string;
  schema_version: string;
  executed_at: string;
  profile: DatasetProfile;
  quality_metrics: QualityMetric[];
  dataset_type_metrics: Record<string, unknown>;
  unsupported_metrics: QualityMetric[];
  split_summary: Record<string, unknown>;
  leakage_findings: LeakageFinding[];
  leakage_limitations: string[];
}

export interface WorkflowBenchmarkResponse {
  workflow_run_id: string;
  project_id: string;
  status: string;
  benchmark_report: BenchmarkReport | null;
  dataset_profile: DatasetProfile | null;
}

export interface ExportedFileInfo {
  relative_path: string;
  format: string;
  split: string;
  record_count: number;
  file_size: number;
  sha256_checksum: string;
  verified: boolean;
}

export interface ExportManifest {
  project_id: string;
  workflow_id: string;
  dataset_name: string;
  dataset_version: number;
  schema_id: string;
  schema_version: string;
  export_timestamp: string;
  export_formats: string[];
  files: ExportedFileInfo[];
  record_counts: Record<string, number>;
  split_counts: Record<string, number>;
  commercial_ready: boolean;
  release_ready: boolean;
}

export interface ChatGPTReviewResult {
  workflow_id: string;
  export_version?: number;
  dataset_name: string;
  review_status: "approved" | "needs_revision" | "blocked";
  findings: Array<{
    severity: "error" | "warning" | "info";
    message: string;
    affected_record_ids: string[];
    recommended_action: string;
  }>;
  severity: "error" | "warning" | "info";
  affected_record_ids: string[];
  recommended_actions: string[];
  reviewer_type: string;
  reviewed_at: string;
  review_package_path?: string | null;
  review_package_checksum: string;
  review_performed: boolean;
}

export interface ImportedReviewEnvelope {
  review_result_id: string;
  export_version: number;
  review_package_path: string;
  imported_at: string;
  verified_by_operator: boolean;
  accepted: boolean;
  review_state:
    | "review_result_imported_unverified"
    | "review_needs_revision"
    | "review_blocked";
  commercial_ready: boolean;
  release_ready: boolean;
  result: ChatGPTReviewResult;
}

export interface ReviewAcceptanceRequest {
  export_version: number;
  review_result_id: string;
  review_package_checksum: string;
  operator_id: string;
  confirm_operator_reviewed: boolean;
}

export interface ReviewAcceptanceRecord {
  acceptance_id: string;
  export_version: number;
  review_result_id: string;
  review_package_checksum: string;
  operator_id: string;
  accepted_at: string;
  confirm_operator_reviewed: boolean;
  commercial_ready: boolean;
  release_ready: boolean;
}

export interface WorkflowExportsResponse {
  workflow_run_id: string;
  project_id: string;
  status: string;
  export_version: number;
  available_export_versions: number[];
  export_manifest: ExportManifest | null;
  review_package_exists: boolean;
  review_package_path: string | null;
  review_package_checksum: string | null;
  review_state: string;
  latest_review_result: ImportedReviewEnvelope | null;
  latest_acceptance: ReviewAcceptanceRecord | null;
  review_history: Array<Record<string, unknown>>;
  artifacts: DatasetArtifact[];
}

export interface ProviderDescriptor {
  provider_id: string;
  display_name: string;
  supported_media_types: string[];
  supports_license_filter: boolean;
  requires_credentials: boolean;
  allowed_download_hosts: string[];
}

export interface SourceLicenseEvidence {
  reported_license_id: string | null;
  reported_license_url: string | null;
  attribution_text: string | null;
  license_evidence_status: "reported" | "unknown" | "conflicting" | "not_applicable";
  classification_summary: string;
  rights_review_required: boolean;
  commercial_ready: boolean;
  release_ready: boolean;
}

export interface SourceItem {
  provider: string;
  provider_item_id: string;
  title: string;
  creator: string | null;
  description: string | null;
  source_page_url: string | null;
  original_media_url: string | null;
  thumbnail_url: string | null;
  media_type: string;
  mime_type: string | null;
  file_size_bytes: number | null;
  license_evidence: SourceLicenseEvidence;
  source_metadata: Record<string, unknown>;
}

export interface SourceSearchResult {
  search_id: string | null;
  provider: string;
  query: string;
  page: number;
  page_size: number;
  total_results: number | null;
  items: SourceItem[];
  warnings: string[];
  searched_at: string;
}

export interface AcquiredSourceItem {
  id: string;
  project_id: string;
  acquisition_run_id: string;
  provider: string;
  provider_item_id: string;
  title: string;
  creator: string | null;
  source_page_url: string | null;
  original_media_url: string | null;
  media_type: string;
  mime_type: string | null;
  acquisition_status: string;
  license_evidence_status: string;
  rights_review_required: boolean;
  commercial_ready: boolean;
  release_ready: boolean;
  relative_storage_path: string | null;
  provenance_path: string | null;
  file_checksum: string | null;
  file_size_bytes: number;
  error_message: string | null;
  created_at: string;
}

export interface AcquisitionRunSummary {
  id: string;
  project_id: string;
  provider: string;
  search_query: string;
  status: string;
  selected_count: number;
  acquired_count: number;
  failed_count: number;
  rejected_count: number;
  manifest_path: string | null;
  manifest_sha256: string | null;
  started_at: string;
  completed_at: string | null;
  error_summary: string[];
}

export interface AcquisitionRunDetail extends AcquisitionRunSummary {
  items: AcquiredSourceItem[];
}

export interface ProvenanceRecord {
  source_item_id: string;
  provider: string;
  provider_item_id: string;
  source_page_url: string | null;
  original_media_url: string | null;
  retrieved_at: string;
  creator: string | null;
  title: string;
  reported_license_id: string | null;
  reported_license_url: string | null;
  attribution_text: string | null;
  media_type: string;
  mime_type: string | null;
  file_size_bytes: number;
  sha256: string;
  relative_storage_path: string;
  license_evidence_status: string;
  classification_summary: string;
  rights_review_required: boolean;
  commercial_ready: boolean;
  release_ready: boolean;
  origin: string;
}

export interface LocalImportReport {
  acquisition_run_id: string;
  source_item_id: string;
  original_filename: string;
  file_format: string;
  sha256: string;
  file_size_bytes: number;
  row_count: number;
  malformed_row_count: number;
  columns: string[];
  warnings: string[];
  relative_storage_path: string;
  provenance_manifest_path: string;
  license_evidence_status: string;
  rights_review_required: boolean;
  commercial_ready: boolean;
  release_ready: boolean;
}

export type IntendedUse =
  | "internal_evaluation"
  | "non_commercial_research"
  | "commercial_use"
  | "redistribution";

export type GateStatus = "passed" | "blocked" | "needs_review" | "not_applicable";
export type QualityDecisionValue =
  | "approved"
  | "changes_requested"
  | "rejected"
  | "not_applicable";
export type RightsDecisionValue =
  | "pending"
  | "approved_with_conditions"
  | "restricted"
  | "rejected"
  | "uncertain";

export interface RightsReviewEntry {
  id: string;
  review_case_id: string;
  acquired_source_item_id: string;
  provider: string;
  provider_item_id: string;
  source_url: string | null;
  recorded_creator: string | null;
  reported_license: string | null;
  license_evidence_status: string;
  commercial_use_decision: RightsDecisionValue;
  redistribution_decision: RightsDecisionValue;
  attribution_requirements: string | null;
  evidence_references: string[];
  operator_id: string | null;
  rationale: string | null;
  reviewed_at: string | null;
}

export interface ReviewDecisionEntry {
  id: string;
  review_case_id: string;
  decision_category: string;
  decision: string;
  operator_id: string;
  rationale: string;
  evidence_references: string[];
  export_version: number;
  export_digest: string;
  created_at: string;
}

export interface ReviewCase {
  id: string;
  project_id: string;
  workflow_run_id: string;
  export_version: number;
  export_digest: string;
  manifest_checksum: string;
  dataset_checksum: string;
  review_package_checksum: string | null;
  intended_use: IntendedUse;
  review_status: string;
  quality_review_status: string;
  rights_review_status: string;
  overall_approval_status: string;
  assigned_reviewer: string | null;
  review_summary: Record<string, unknown>;
  blockers: string[];
  decisions: ReviewDecisionEntry[];
  rights_reviews: RightsReviewEntry[];
  created_at: string;
  updated_at: string;
  completed_at: string | null;
}

export interface VerifiedEvidenceBundle {
  project_id: string;
  project_slug: string;
  workflow_run_id: string;
  export_version: number;
  export_digest: string;
  manifest_path: string;
  manifest_checksum: string;
  dataset_checksum: string;
  review_package_checksum: string | null;
  integrity_verified: boolean;
  integrity_errors: string[];
  missing_mandatory_reports: string[];
  export_manifest: Record<string, unknown>;
  dataset_card_present: boolean;
  dataset_card_excerpt: string | null;
  schema_summary: Record<string, unknown>;
  validation_report: Record<string, unknown> | null;
  deduplication_report: Record<string, unknown> | null;
  benchmark_report: Record<string, unknown> | null;
  split_report: Record<string, unknown> | null;
  provenance_summary: Record<string, unknown>;
  acquired_sources: Array<Record<string, unknown>>;
  synthetic_only: boolean;
  synthetic_has_source_dependency: boolean;
  chatgpt_review_imported: Record<string, unknown> | null;
  chatgpt_review_acceptance: Record<string, unknown> | null;
}

export interface GateResult {
  gate_name: string;
  status: GateStatus;
  reasons: string[];
  evidence_references: string[];
  export_version: number;
  export_digest: string;
  evaluated_at: string;
}

export interface GateEvaluationResponse {
  review_case_id: string;
  project_id: string;
  workflow_run_id: string;
  export_version: number;
  export_digest: string;
  intended_use: IntendedUse;
  release_eligible: boolean;
  blocking_reasons: string[];
  gates: GateResult[];
  evaluated_at: string;
  disclaimer: string;
}

export interface ReleaseRecord {
  id: string;
  project_id: string;
  workflow_run_id: string;
  review_case_id: string;
  export_version: number;
  export_digest: string;
  intended_use: IntendedUse;
  release_decision: "approved" | "withdrawn";
  quality_gate_result: string;
  rights_gate_result: string;
  provenance_gate_result: string;
  gate_results: Record<string, unknown>;
  approval_evidence: Record<string, unknown>;
  operator_id: string;
  rationale: string;
  snapshot_path: string;
  snapshot_sha256: string;
  snapshot_integrity_verified: boolean;
  snapshot_integrity_error: string | null;
  withdrawn_at: string | null;
  withdrawn_by: string | null;
  withdrawal_reason: string | null;
  created_at: string;
  disclaimer: string;
}

export interface AuditEventEntry {
  id: string;
  review_case_id: string | null;
  release_record_id: string | null;
  event_type: string;
  actor_id: string;
  previous_status: string | null;
  new_status: string | null;
  reason: string;
  evidence_references: string[];
  request_id: string | null;
  created_at: string;
}

export type SystemRole = "ADMIN" | "USER";
export type ProjectRole =
  | "PROJECT_OWNER"
  | "CONTRIBUTOR"
  | "REVIEWER"
  | "VIEWER";

export interface AuthUser {
  id: string;
  username: string;
  email: string;
  display_name: string;
  system_role: SystemRole;
  is_active: boolean;
  must_reset_password: boolean;
  created_at: string;
}

export interface AuthSession {
  user: AuthUser;
  csrf_token: string | null;
  expires_at: string;
}

export interface ProjectMembership {
  id: string;
  project_id: string;
  user_id: string;
  username: string;
  email: string;
  display_name: string;
  role: ProjectRole;
  created_at: string;
}

export type ModalityScope = "text" | "tabular";
export type DiagnosticSeverity = "error" | "warning" | "info";

export interface IntelligenceFinding {
  finding_id: string;
  category: string;
  severity: DiagnosticSeverity;
  title: string;
  description: string;
  evidence: Record<string, unknown>;
  affected_count: number;
  recommended_action: string;
  measurement_type: "measured" | "heuristic";
}

export interface SpecDiagnosticReport {
  specification_id: string;
  dataset_name: string;
  dataset_type: string;
  modality: ModalityScope;
  valid_for_generation: boolean;
  error_count: number;
  warning_count: number;
  info_count: number;
  findings: IntelligenceFinding[];
  recommendations: string[];
  analyzed_at: string;
}

export interface ScriptDiagnostics {
  total_script_chars: number;
  kannada_char_count: number;
  latin_char_count: number;
  other_alpha_char_count: number;
  kannada_char_ratio: number;
  latin_char_ratio: number;
  records_with_kannada: number;
  records_with_latin: number;
  records_mixed_kannada_latin: number;
  records_without_kannada_or_latin: number;
  declared_languages: string[];
  checks_performed: string[];
  checks_not_performed: string[];
}

export interface TextIntelligenceSummary {
  record_count: number;
  text_fields: string[];
  label_field: string | null;
  exact_duplicate_count: number;
  normalized_duplicate_count: number;
  near_duplicate_count: number;
  semantic_similarity_checked: boolean;
  semantic_near_duplicate_count: number | null;
  class_distribution: Record<string, number>;
  imbalance_ratio: number | null;
  vocabulary_size: number;
  type_token_ratio: number;
  repeated_template_count: number;
  length_anomalies_count: number;
  malformed_or_contradictory_count: number;
  edge_case_counts: Record<string, number>;
  min_char_length: number | null;
  max_char_length: number | null;
  avg_char_length: number | null;
  script_diagnostics?: ScriptDiagnostics | null;
}

export interface NumericColumnStats {
  column: string;
  count: number;
  null_count: number;
  min_value: number | null;
  max_value: number | null;
  mean_value: number | null;
  std_value: number | null;
  q1: number | null;
  q3: number | null;
  iqr_outlier_count: number;
  range_violation_count: number;
}

export interface TabularIntelligenceSummary {
  row_count: number;
  column_count: number;
  columns: string[];
  schema_mismatch_count: number;
  null_counts_by_column: Record<string, number>;
  null_rates_by_column: Record<string, number>;
  type_violation_counts: Record<string, number>;
  duplicate_row_count: number;
  duplicate_key_count: number;
  key_column: string | null;
  categorical_distributions: Record<string, Record<string, number>>;
  numeric_stats: NumericColumnStats[];
  constant_columns: string[];
  low_information_columns: string[];
  high_correlation_pairs: Array<Record<string, unknown>>;
  cross_column_violation_count: number;
  leakage_indicator_count: number;
}

export interface CategoryCoverageItem {
  name: string;
  expected_count: number | null;
  expected_ratio: number | null;
  observed_count: number;
  observed_ratio: number;
  status: "missing" | "underrepresented" | "balanced" | "overrepresented" | "unexpected";
}

export interface CoverageAnalysis {
  target_size: number | null;
  observed_size: number;
  size_completion_ratio: number | null;
  expected_categories: string[];
  missing_categories: string[];
  underrepresented_categories: string[];
  overrepresented_categories: string[];
  missing_attributes: string[];
  category_breakdown: CategoryCoverageItem[];
  measured_coverage_ratio: number | null;
  heuristic_edge_case_coverage: Record<string, number>;
}

export interface RegenerationAttemptRecord {
  attempt: number;
  target_categories: string[];
  generated_count: number;
  validated_accepted_count: number;
  rejected_count: number;
  status: "succeeded" | "partial" | "failed";
  error: string | null;
}

export interface RegenerationOutcome {
  regeneration_id: string;
  reason: string;
  target_categories: string[];
  max_attempts: number;
  attempts_executed: number;
  existing_accepted_preserved: number;
  newly_accepted_count: number;
  total_rejected_count: number;
  resulting_record_count: number;
  output_artifact_id: string | null;
  output_artifact_version: number | null;
  status: "succeeded" | "partial" | "failed";
  attempts: RegenerationAttemptRecord[];
  executed_at: string;
}

export interface DatasetIntelligenceReport {
  report_id: string;
  report_version: number;
  project_id: string;
  specification_id: string;
  workflow_run_id: string | null;
  dataset_artifact_id: string | null;
  modality: ModalityScope;
  dataset_name: string;
  dataset_type: string;
  record_count: number;
  schema_summary: Record<string, unknown>;
  findings: IntelligenceFinding[];
  findings_by_severity: Record<string, number>;
  duplicate_summary: Record<string, unknown>;
  coverage_analysis: CoverageAnalysis;
  text_summary: TextIntelligenceSummary | null;
  tabular_summary: TabularIntelligenceSummary | null;
  regeneration_outcomes: RegenerationOutcome[];
  recommendations: string[];
  limitations: string[];
  checks_not_performed: string[];
  deterministic_fingerprint: string;
  generated_at: string;
}
