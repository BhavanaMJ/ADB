import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { IntelligencePanel } from "./components/IntelligencePanel";
import { apiClient } from "./api/client";
import type { DatasetIntelligenceReport, DatasetSpecification } from "./types/api";

vi.mock("./api/client", () => ({
  apiClient: {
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
});

