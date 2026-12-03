import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { IntelligencePanel } from "./components/IntelligencePanel";
import { WorkflowPanel } from "./components/WorkflowPanel";
import { apiClient } from "./api/client";
import type {
  AuthUser,
  DatasetIntelligenceReport,
  DatasetSpecification,
} from "./types/api";

vi.mock("./api/client", () => ({
  apiClient: {
    getMe: vi.fn(),
    login: vi.fn(),
    logout: vi.fn(),
    changePassword: vi.fn(),
    getSystemHealth: vi.fn(),
    listProjects: vi.fn(),
    listLLMProviders: vi.fn(),
    listAgents: vi.fn(),
    listSpecifications: vi.fn(),
    getProjectStorage: vi.fn(),
    listProjectWorkflows: vi.fn(),
    listProjectArtifacts: vi.fn(),
    getMyProjectRole: vi.fn(),
    listAcquisitionProviders: vi.fn(),
    listAcquisitionRuns: vi.fn(),
    listAcquiredItems: vi.fn(),
    listReviewCases: vi.fn(),
    listReleases: vi.fn(),
    listUsers: vi.fn(),
    listProjectMemberships: vi.fn(),
    listIntelligenceReports: vi.fn(),
    runSpecDiagnostics: vi.fn(),
    analyzeDatasetIntelligence: vi.fn(),
    regenerateDeficientRecords: vi.fn(),
  },
}));

const mockedClient = vi.mocked(apiClient);

const sampleSpec: DatasetSpecification = {
  id: "spec-1",
  project_id: "proj-1",
  version: 1,
  dataset_name: "Support Intents",
  dataset_type: "intent_classification",
  description: "Customer support intent dataset",
  target_size: 20,
  schema_definition: {},
  taxonomy: { classes: ["billing", "cancellation"] },
  language_requirements: {},
  quality_requirements: {},
  generation_configuration: {},
  acceptance_criteria: {},
  created_at: "2026-12-02T00:00:00Z",
  updated_at: "2026-12-02T00:00:00Z",
};

const sampleReport: DatasetIntelligenceReport = {
  report_id: "rep-1",
  report_version: 1,
  project_id: "proj-1",
  specification_id: "spec-1",
  workflow_run_id: "wf-1",
  dataset_artifact_id: "art-1",
  modality: "text",
  dataset_name: "Support Intents",
  dataset_type: "intent_classification",
  record_count: 10,
  schema_summary: {},
  findings: [
    {
      finding_id: "coverage_missing_categories",
      category: "coverage",
      severity: "error",
      title: "Expected taxonomy categories have zero records",
      description: "Missing categories: cancellation.",
      evidence: { missing_categories: ["cancellation"] },
      affected_count: 1,
      recommended_action: "Target regeneration for missing categories: cancellation.",
      measurement_type: "measured",
    },
  ],
  findings_by_severity: { error: 1, warning: 0, info: 0 },
  duplicate_summary: { exact_duplicate_count: 1 },
  coverage_analysis: {
    target_size: 20,
    observed_size: 10,
    size_completion_ratio: 0.5,
    expected_categories: ["billing", "cancellation"],
    missing_categories: ["cancellation"],
    underrepresented_categories: [],
    overrepresented_categories: [],
    missing_attributes: [],
    category_breakdown: [],
    measured_coverage_ratio: 0.5,
    heuristic_edge_case_coverage: {},
  },
  text_summary: {
    record_count: 10,
    text_fields: ["text"],
    label_field: "intent",
    exact_duplicate_count: 1,
    normalized_duplicate_count: 0,
    near_duplicate_count: 0,
    semantic_similarity_checked: false,
    semantic_near_duplicate_count: null,
    class_distribution: { billing: 10 },
    imbalance_ratio: null,
    vocabulary_size: 40,
    type_token_ratio: 0.65,
    repeated_template_count: 0,
    length_anomalies_count: 0,
    malformed_or_contradictory_count: 0,
    edge_case_counts: {},
    min_char_length: 12,
    max_char_length: 80,
    avg_char_length: 35,
  },
  tabular_summary: null,
  regeneration_outcomes: [],
  recommendations: ["Target regeneration for missing categories: cancellation."],
  limitations: ["Phase 8 covers text and tabular datasets only."],
  checks_not_performed: ["LLM/embedding semantic similarity (disabled)."],
  deterministic_fingerprint: "abcdef1234567890",
  generated_at: "2026-12-02T00:00:00Z",
};

describe("IntelligencePanel Phase 8 UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockedClient.listIntelligenceReports.mockResolvedValue([sampleReport]);
  });

  it("renders spec diagnostics, versioned intelligence report, and targeted regeneration", async () => {
    mockedClient.runSpecDiagnostics.mockResolvedValue({
      specification_id: "spec-1",
      dataset_name: "Support Intents",
      dataset_type: "intent_classification",
      modality: "text",
      valid_for_generation: true,
      error_count: 0,
      warning_count: 0,
      info_count: 0,
      findings: [],
      recommendations: [],
      analyzed_at: "2026-12-02T00:00:00Z",
    });
    mockedClient.regenerateDeficientRecords.mockResolvedValue({
      regeneration_id: "regen-1",
      reason: "Fill missing cancellation",
      target_categories: ["cancellation"],
      max_attempts: 2,
      attempts_executed: 1,
      existing_accepted_preserved: 10,
      newly_accepted_count: 2,
      total_rejected_count: 0,
      resulting_record_count: 12,
      output_artifact_id: "art-2",
      output_artifact_version: 2,
      status: "succeeded",
      attempts: [],
      executed_at: "2026-12-02T00:00:00Z",
    });

    render(
      <IntelligencePanel
        projectId="proj-1"
        specifications={[sampleSpec]}
        activeWorkflowId="wf-1"
        canModify={true}
      />
    );

    expect(await screen.findByText(/Text Intelligence Summary/)).toBeInTheDocument();
    expect(screen.getByText(/Expected taxonomy categories have zero records/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Run Spec Diagnostics" }));
    expect(await screen.findByText("Ready for generation")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Target Categories"), {
      target: { value: "cancellation" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Regenerate Deficient" }));
    await waitFor(() =>
      expect(mockedClient.regenerateDeficientRecords).toHaveBeenCalled()
    );
    expect(await screen.findByText(/Preserved: 10/)).toBeInTheDocument();
  });

  it("hides mutation controls when canModify is false (read-only reviewer)", async () => {
    render(
      <IntelligencePanel
        projectId="proj-1"
        specifications={[sampleSpec]}
        activeWorkflowId="wf-1"
        canModify={false}
      />
    );

    expect(await screen.findByText(/Text Intelligence Summary/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Analyze Dataset" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Regenerate Deficient" })).not.toBeInTheDocument();
    expect(screen.getByText(/Read-only view/)).toBeInTheDocument();
  });

  it.each([
    { role: "CONTRIBUTOR", expectModify: true },
    { role: "REVIEWER", expectModify: false },
    { role: "VIEWER", expectModify: false },
    { role: null, expectModify: false },
  ])(
    "App passes permission-aware canModify=$expectModify for project role=$role",
    async ({ role, expectModify }) => {
      const regularUser: AuthUser = {
        id: "u-1",
        username: "member",
        email: "member@example.com",
        display_name: "Member",
        system_role: "USER",
        is_active: true,
        must_reset_password: false,
        created_at: "2026-12-02T00:00:00Z",
      };
      mockedClient.getMe.mockResolvedValue({
        user: regularUser,
        csrf_token: "csrf-1",
        expires_at: "2026-12-03T00:00:00Z",
      });
      mockedClient.getSystemHealth.mockResolvedValue({
        status: "ok",
        service: "ADB",
        version: "0.1.0",
        environment: "test",
        database_ok: true,
        storage_ok: true,
        timestamp: "2026-12-02T00:00:00Z",
      });
      mockedClient.listProjects.mockResolvedValue({
        items: [
          {
            id: "proj-1",
            name: "Proj1",
            slug: "proj1",
            description: "Desc",
            category: "qa",
            status: "DRAFT",
            storage_path: "/tmp/proj1",
            created_at: "2026-12-02T00:00:00Z",
            updated_at: "2026-12-02T00:00:00Z",
          },
        ],
        total: 1,
        page: 1,
        page_size: 20,
      });
      mockedClient.listLLMProviders.mockResolvedValue({ providers: [] });
      mockedClient.listAgents.mockResolvedValue([]);
      mockedClient.listSpecifications.mockResolvedValue([sampleSpec]);
      mockedClient.getProjectStorage.mockResolvedValue({
        usage: {
          project_slug: "proj1",
          workspace_path: "/tmp/proj1",
          file_count: 0,
          total_bytes: 0,
          exists: true,
          directory_count: 0,
        },
        files: [],
      });
      mockedClient.listProjectWorkflows.mockResolvedValue([]);
      mockedClient.listProjectArtifacts.mockResolvedValue([]);
      mockedClient.listAcquisitionProviders.mockResolvedValue([]);
      mockedClient.listAcquisitionRuns.mockResolvedValue([]);
      mockedClient.listAcquiredItems.mockResolvedValue([]);
      mockedClient.listReviewCases.mockResolvedValue([]);
      mockedClient.listReleases.mockResolvedValue([]);
      if (role === null) {
        mockedClient.getMyProjectRole.mockRejectedValue(new Error("Forbidden"));
      } else {
        mockedClient.getMyProjectRole.mockResolvedValue({ role });
      }

      render(<App />);

      expect(
        await screen.findByText(/Dataset Intelligence & Optimization/)
      ).toBeInTheDocument();

      if (expectModify) {
        await waitFor(() =>
          expect(
            screen.getByRole("button", { name: "Analyze Dataset" })
          ).toBeInTheDocument()
        );
        expect(
          screen.getByRole("button", { name: "Regenerate Deficient" })
        ).toBeInTheDocument();
      } else {
        await waitFor(() =>
          expect(screen.getByText(/Read-only view/)).toBeInTheDocument()
        );
        expect(
          screen.queryByRole("button", { name: "Analyze Dataset" })
        ).not.toBeInTheDocument();
        expect(
          screen.queryByRole("button", { name: "Regenerate Deficient" })
        ).not.toBeInTheDocument();
      }
    }
  );
});

describe("WorkflowPanel Phase 9 Intelligence & Opt-In", () => {
  it("defaults targeted regeneration to OFF, supports explicit opt-in, and renders summary", async () => {
    const onStartWorkflow = vi.fn().mockResolvedValue(undefined);
    const noop = vi.fn().mockResolvedValue(undefined);

    render(
      <WorkflowPanel
        specifications={[sampleSpec]}
        workflows={[
          {
            id: "wf-9",
            project_id: "proj-1",
            specification_id: "spec-1",
            status: "completed_with_warnings",
            current_stage: "exporter",
            revision_count: 0,
            max_revisions: 2,
            enable_targeted_regeneration: true,
            cancellation_requested: false,
            clarification_request: null,
            warnings: [],
            errors: [],
            output_summary: {
              spec_diagnostics_result: { valid_for_generation: true, error_count: 0 },
              intelligence_status: "passed",
              regeneration_attempts: 1,
              remaining_deficiencies: ["underrepresented:cancellation"],
            },
            started_at: null,
            completed_at: null,
            created_at: "2026-12-03T00:00:00Z",
            updated_at: "2026-12-03T00:00:00Z",
          },
        ]}
        activeDetail={{
          id: "wf-9",
          project_id: "proj-1",
          specification_id: "spec-1",
          status: "completed_with_warnings",
          current_stage: "exporter",
          revision_count: 0,
          max_revisions: 2,
          enable_targeted_regeneration: true,
          cancellation_requested: false,
          clarification_request: null,
          warnings: [],
          errors: [],
          output_summary: {
            spec_diagnostics_result: { valid_for_generation: true, error_count: 0 },
            intelligence_status: "passed",
            regeneration_attempts: 1,
            remaining_deficiencies: ["underrepresented:cancellation"],
          },
          started_at: null,
          completed_at: null,
          created_at: "2026-12-03T00:00:00Z",
          updated_at: "2026-12-03T00:00:00Z",
          agent_runs: [],
          events: [],
        }}
        loading={false}
        canModify={true}
        onStartWorkflow={onStartWorkflow}
        onSelectWorkflow={noop}
        onRefreshWorkflow={noop}
        onCancelWorkflow={noop}
        onSupplyDecision={noop}
      />
    );

    const checkbox = screen.getByLabelText(
      "Enable targeted regeneration for this workflow"
    );
    expect(checkbox).not.toBeChecked();

    fireEvent.click(screen.getByRole("button", { name: "Start Workflow" }));
    await waitFor(() =>
      expect(onStartWorkflow).toHaveBeenCalledWith("spec-1", [], false)
    );

    fireEvent.click(checkbox);
    expect(checkbox).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Start Workflow" }));
    await waitFor(() =>
      expect(onStartWorkflow).toHaveBeenCalledWith("spec-1", [], true)
    );

    expect(
      screen.getByText(/Intelligence & Regeneration Summary/)
    ).toBeInTheDocument();
    expect(screen.getByText(/Enabled \(opt-in\)/)).toBeInTheDocument();
    expect(screen.getByText(/Regeneration Attempts: 1/)).toBeInTheDocument();
    expect(
      screen.getByText(/underrepresented:cancellation/)
    ).toBeInTheDocument();
  });

  it("hides workflow start and regeneration opt-in for read-only roles", () => {
    const noop = vi.fn().mockResolvedValue(undefined);
    render(
      <WorkflowPanel
        specifications={[sampleSpec]}
        workflows={[]}
        activeDetail={null}
        loading={false}
        canModify={false}
        onStartWorkflow={noop}
        onSelectWorkflow={noop}
        onRefreshWorkflow={noop}
        onCancelWorkflow={noop}
        onSupplyDecision={noop}
      />
    );

    expect(
      screen.queryByRole("button", { name: "Start Workflow" })
    ).not.toBeInTheDocument();
    expect(
      screen.queryByLabelText("Enable targeted regeneration for this workflow")
    ).not.toBeInTheDocument();
    expect(screen.getByText(/Read-only workflow view/)).toBeInTheDocument();
  });
});

