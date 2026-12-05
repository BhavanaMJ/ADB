import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { ArtifactExplorerPanel } from "./components/ArtifactExplorerPanel";
import { BenchmarkDashboardPanel } from "./components/BenchmarkDashboardPanel";
import { ExportDashboardPanel } from "./components/ExportDashboardPanel";
import { QualityDashboardPanel } from "./components/QualityDashboardPanel";
import { ReviewStatusPanel } from "./components/ReviewStatusPanel";

function mockFetch(routes: Record<string, unknown>, failProjects = false) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = init?.method ?? "GET";

    if (url.endsWith("/api/v1/auth/me")) {
      return {
        ok: true,
        json: async () => ({
          user: {
            id: "u-admin",
            username: "admin",
            email: "admin@example.com",
            display_name: "Admin",
            system_role: "ADMIN",
            is_active: true,
            must_reset_password: false,
            created_at: "2026-12-02T00:00:00Z",
          },
          csrf_token: "csrf-test",
          expires_at: "2026-12-03T00:00:00Z",
        }),
      } as Response;
    }
    if (url.endsWith("/my-role")) {
      return { ok: true, json: async () => ({ role: "ADMIN" }) } as Response;
    }
    if (url.endsWith("/api/v1/auth/users") || url.includes("/memberships") || url.includes("/intelligence/reports")) {
      return { ok: true, json: async () => [] } as Response;
    }
    if (url.endsWith("/api/v1/system/health")) {
      return { ok: true, json: async () => routes.systemHealth } as Response;
    }
    if (url.endsWith("/api/v1/agents")) {
      return { ok: true, json: async () => routes.agents ?? [] } as Response;
    }
    if (url.includes("/workflows") && method === "GET" && !url.includes("/api/v1/workflows/")) {
      return { ok: true, json: async () => routes.workflows ?? [] } as Response;
    }
    if (url.includes("/workflows") && method === "POST" && url.includes("/projects/")) {
      return { ok: true, json: async () => routes.startedWorkflow } as Response;
    }
    if (url.includes("/api/v1/workflows/") && url.endsWith("/cancel")) {
      return { ok: true, json: async () => routes.cancelledWorkflow } as Response;
    }
    if (url.includes("/api/v1/workflows/") && url.endsWith("/decision")) {
      return { ok: true, json: async () => routes.resumedWorkflow } as Response;
    }
    if (url.includes("/api/v1/workflows/") && method === "GET") {
      return { ok: true, json: async () => routes.workflowDetail } as Response;
    }
    if (
      url.includes("/api/v1/projects") &&
      method === "GET" &&
      !url.includes("/specifications") &&
      !url.includes("/storage")
    ) {
      if (failProjects) {
        return {
          ok: false,
          status: 500,
          json: async () => ({ detail: "Database offline" }),
        } as Response;
      }
      return { ok: true, json: async () => routes.projects } as Response;
    }
    if (url.endsWith("/api/v1/projects") && method === "POST") {
      return { ok: true, json: async () => routes.createdProject } as Response;
    }
    if (url.includes("/specifications")) {
      return { ok: true, json: async () => routes.specifications ?? [] } as Response;
    }
    if (url.includes("/storage")) {
      return { ok: true, json: async () => routes.storage } as Response;
    }
    if (url.endsWith("/api/v1/llm/providers")) {
      return { ok: true, json: async () => routes.providers } as Response;
    }
    return { ok: true, json: async () => ({}) } as Response;
  });
}

describe("App Phase 1 & Phase 2 Dashboard", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("renders projects, specifications, storage, provider status, and registered agents", async () => {
    const project = {
      id: "11111111-1111-1111-1111-111111111111",
      name: "Climate QA",
      slug: "climate-qa",
      description: "Climate dataset",
      category: "qa",
      status: "DRAFT",
      storage_path: "/tmp/projects/climate-qa",
      created_at: "2026-12-02T00:00:00Z",
      updated_at: "2026-12-02T00:00:00Z",
    };

    vi.stubGlobal(
      "fetch",
      mockFetch({
        systemHealth: {
          status: "ok",
          service: "ADB",
          version: "0.1.0",
          environment: "development",
          database_ok: true,
          storage_ok: true,
          timestamp: "2026-12-02T00:00:00Z",
        },
        projects: { items: [project], total: 1, page: 1, page_size: 20 },
        specifications: [
          {
            id: "22222222-2222-2222-2222-222222222222",
            project_id: project.id,
            version: 1,
            dataset_name: "ClimateQA",
            dataset_type: "qa-pairs",
            description: "v1 spec",
            target_size: 100,
            schema_definition: {},
            taxonomy: {},
            language_requirements: {},
            quality_requirements: {},
            generation_configuration: {},
            acceptance_criteria: {},
            created_at: "2026-12-02T00:00:00Z",
            updated_at: "2026-12-02T00:00:00Z",
          },
        ],
        storage: {
          usage: {
            project_slug: "climate-qa",
            workspace_path: "/tmp/projects/climate-qa",
            exists: true,
            total_bytes: 0,
            file_count: 0,
            directory_count: 14,
          },
          files: [],
        },
        providers: {
          providers: [
            {
              provider: "OPENROUTER",
              configured: false,
              base_url: "https://openrouter.ai/api/v1",
              default_model: "",
              paid_api_enabled: false,
              free_only: true,
            },
          ],
        },
        agents: [
          {
            agent_name: "planner",
            description: "Plans datasets",
            uses_llm: true,
            prompt_version: "v1",
            capabilities: ["plan_generation"],
          },
        ],
        workflows: [
          {
            id: "44444444-4444-4444-4444-444444444444",
            project_id: project.id,
            specification_id: "22222222-2222-2222-2222-222222222222",
            status: "waiting_for_input",
            current_stage: "planner",
            revision_count: 0,
            max_revisions: 2,
            cancellation_requested: false,
            clarification_request: { questions: ["Specify target_size"] },
            warnings: ["Clarification needed"],
            errors: [],
            output_summary: {},
            started_at: null,
            completed_at: null,
            created_at: "2026-12-02T00:00:00Z",
            updated_at: "2026-12-02T00:00:00Z",
          },
        ],
        workflowDetail: {
          id: "44444444-4444-4444-4444-444444444444",
          project_id: project.id,
          specification_id: "22222222-2222-2222-2222-222222222222",
          status: "waiting_for_input",
          current_stage: "planner",
          revision_count: 0,
          max_revisions: 2,
          cancellation_requested: false,
          clarification_request: { questions: ["Specify target_size"] },
          warnings: ["Clarification needed"],
          errors: [],
          output_summary: {},
          started_at: null,
          completed_at: null,
          created_at: "2026-12-02T00:00:00Z",
          updated_at: "2026-12-02T00:00:00Z",
          agent_runs: [
            {
              id: "55555555-5555-5555-5555-555555555555",
              workflow_run_id: "44444444-4444-4444-4444-444444444444",
              agent_name: "planner",
              stage_order: 1,
              attempt: 1,
              status: "needs_clarification",
              warnings: [],
              errors: [],
              model_provider: null,
              model_name: null,
              prompt_version: "v1",
              duration_ms: 4.2,
              started_at: null,
              completed_at: null,
            },
          ],
          events: [],
        },
        cancelledWorkflow: {
          id: "44444444-4444-4444-4444-444444444444",
          status: "cancelled",
        },
      })
    );

    render(<App />);
    expect(await screen.findByText("Projects (1)")).toBeInTheDocument();
    expect(await screen.findByText("Registered Agents (1)")).toBeInTheDocument();
    expect(await screen.findByText(/Action Required: Workflow Waiting for Input/i)).toBeInTheDocument();
    expect(await screen.findByText(/Clarification needed/i)).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /Cancel Workflow/i })).toBeInTheDocument();
    expect(screen.queryByText(/Phase 1 Infrastructure/i)).not.toBeInTheDocument();

    // Verify top-level navigation tabs and 5-step workspace stepper
    const sysTab = screen.getByRole("tab", { name: "System & Providers" });
    const adminTab = screen.getByRole("tab", { name: "Admin & Access" });
    const workspaceTab = screen.getByRole("tab", { name: "Workspace" });

    fireEvent.click(sysTab);
    expect(sysTab).toHaveAttribute("aria-selected", "true");
    fireEvent.click(adminTab);
    expect(adminTab).toHaveAttribute("aria-selected", "true");
    fireEvent.click(workspaceTab);
    expect(workspaceTab).toHaveAttribute("aria-selected", "true");

    for (const stepLabel of [
      /Step 1\s+.*Define/i,
      /Step 2\s+.*Sources/i,
      /Step 3\s+.*Generate/i,
      /Step 4\s+.*Analyze/i,
      /Step 5\s+.*Review/i,
    ]) {
      const stepTab = screen.getByRole("tab", { name: stepLabel });
      fireEvent.click(stepTab);
      expect(stepTab).toHaveAttribute("aria-selected", "true");
    }
  });

  it("creates a new project through the form", async () => {
    const createdProject = {
      id: "33333333-3333-3333-3333-333333333333",
      name: "Finance Corpus",
      slug: "finance-corpus",
      description: null,
      category: "instruction-tuning",
      status: "DRAFT",
      storage_path: "/tmp/projects/finance-corpus",
      created_at: "2026-12-02T00:00:00Z",
      updated_at: "2026-12-02T00:00:00Z",
    };

    vi.stubGlobal(
      "fetch",
      mockFetch({
        systemHealth: {
          status: "ok",
          service: "ADB",
          version: "0.1.0",
          environment: "development",
          database_ok: true,
          storage_ok: true,
          timestamp: "2026-12-02T00:00:00Z",
        },
        projects: { items: [], total: 0, page: 1, page_size: 20 },
        createdProject,
        specifications: [],
        storage: {
          usage: {
            project_slug: "finance-corpus",
            workspace_path: "/tmp/projects/finance-corpus",
            exists: true,
            total_bytes: 0,
            file_count: 0,
            directory_count: 14,
          },
          files: [],
        },
        providers: { providers: [] },
        agents: [],
        workflows: [],
      })
    );

    render(<App />);
    expect(await screen.findByText(/No projects yet/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/Project Name/i), {
      target: { value: "Finance Corpus" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Create Project/i }));

    await waitFor(() => {
      expect(screen.getByText("Projects (1)")).toBeInTheDocument();
    });
  });

  it("displays API error state when backend fails", async () => {
    vi.stubGlobal(
      "fetch",
      mockFetch(
        {
          systemHealth: {
            status: "ok",
            service: "ADB",
            version: "0.1.0",
            environment: "development",
            database_ok: true,
            storage_ok: true,
            timestamp: "2026-12-02T00:00:00Z",
          },
          providers: { providers: [] },
          agents: [],
        },
        true
      )
    );

    render(<App />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/Database offline/i);
  });

  it("renders Phase 3 quality, benchmark, export, artifact, and review panels", () => {
    render(
      <div>
        <QualityDashboardPanel
          loading={false}
          quality={{
            workflow_run_id: "wf-1",
            project_id: "proj-1",
            status: "completed",
            validation_report: {
              workflow_id: "wf-1",
              project_id: "proj-1",
              dataset_name: "DemoQA",
              schema_id: "qa-pairs",
              schema_version: "v1",
              validation_timestamp: "2026-12-02T00:00:00Z",
              total_records: 4,
              valid_records: 4,
              invalid_records: 0,
              warning_count: 1,
              error_count: 0,
              info_count: 0,
              duplicate_record_ids: [],
              passed: true,
              status: "passed_with_warnings",
              findings: [
                {
                  rule_id: "QUALITY_PROVENANCE_COMPLETENESS",
                  severity: "warning",
                  record_id: "r1",
                  field: "source",
                  message: "Missing source attribution",
                  recommended_correction: "Attach source_id",
                  blocking: false,
                },
              ],
              summary_by_severity: { error: 0, warning: 1, info: 0 },
              provenance_summary: {},
            },
            deduplication_report: {
              metrics: {
                input_record_count: 6,
                unique_record_count: 4,
                exact_duplicate_count: 1,
                normalized_duplicate_count: 1,
                near_duplicate_candidate_count: 0,
                rejected_duplicate_count: 2,
                accepted_record_count: 4,
                duplicate_percentage: 33.33,
                detection_method_counts: { exact_hash: 1, normalized_text: 1 },
              },
            },
          }}
        />
        <BenchmarkDashboardPanel
          loading={false}
          benchmark={{
            workflow_run_id: "wf-1",
            project_id: "proj-1",
            status: "completed",
            dataset_profile: null,
            benchmark_report: {
              workflow_id: "wf-1",
              dataset_name: "DemoQA",
              dataset_type: "qa-pairs",
              schema_id: "qa-pairs",
              schema_version: "v1",
              executed_at: "2026-12-02T00:00:00Z",
              profile: {
                total_records: 4,
                unique_records: 4,
                duplicate_records: 0,
                dataset_size_bytes: 512,
                schema_validity_percentage: 100.0,
                origin_distribution: { synthetic: 4 },
                category_distribution: { science: 3, history: 1 },
                label_distribution: {},
                class_imbalance_ratio: 3.0,
                field_profiles: [],
                split_counts: { full: 4 },
              },
              quality_metrics: [
                {
                  name: "completeness",
                  value: 100.0,
                  scale: "0-100",
                  unit: "percent",
                  formula: "populated / total * 100",
                  interpretation: "All required fields populated",
                  supported: true,
                  status: "computed",
                  missing_prerequisites: [],
                },
              ],
              dataset_type_metrics: {},
              unsupported_metrics: [
                {
                  name: "model_accuracy",
                  value: null,
                  scale: "0.0-1.0",
                  unit: "ratio",
                  formula: "correct / total",
                  interpretation: "Requires prediction and ground truth fields",
                  supported: false,
                  status: "unsupported",
                  missing_prerequisites: ["prediction_field"],
                },
              ],
              split_summary: {},
              leakage_findings: [],
              leakage_limitations: [],
            },
          }}
        />
        <ExportDashboardPanel
          loading={false}
          exportsData={{
            workflow_run_id: "wf-1",
            project_id: "proj-1",
            status: "completed",
            export_version: 1,
            available_export_versions: [1],
            review_package_exists: true,
            review_package_path:
              "workflows/wf-1/07_packaging/v1/08_chatgpt_review/chatgpt_review_package.zip",
            review_package_checksum: "abc123",
            review_state: "review_pending",
            latest_review_result: null,
            latest_acceptance: null,
            review_history: [],
            export_manifest: {
              project_id: "proj-1",
              workflow_id: "wf-1",
              dataset_name: "DemoQA",
              dataset_version: 1,
              schema_id: "qa-pairs",
              schema_version: "v1",
              export_timestamp: "2026-12-02T00:00:00Z",
              export_formats: ["jsonl", "parquet", "huggingface"],
              files: [
                {
                  relative_path: "07_packaging/jsonl/dataset.jsonl",
                  format: "jsonl",
                  split: "full",
                  record_count: 4,
                  file_size: 512,
                  sha256_checksum: "deadbeef12345678",
                  verified: true,
                },
              ],
              record_counts: { full: 4 },
              split_counts: { full: 4 },
              commercial_ready: false,
              release_ready: false,
            },
            artifacts: [
              {
                id: "art-1",
                project_id: "proj-1",
                workflow_run_id: "wf-1",
                artifact_type: "packaging",
                artifact_format: "jsonl",
                relative_path: "07_packaging/jsonl/dataset.jsonl",
                filename: "dataset.jsonl",
                mime_type: "application/x-ndjson",
                file_size: 512,
                sha256_checksum: "deadbeef12345678",
                record_count: 4,
                summary_metadata: {},
                version: 1,
                created_at: "2026-12-02T00:00:00Z",
                updated_at: "2026-12-02T00:00:00Z",
              },
            ],
          }}
        />
        <ReviewStatusPanel
          workflowRunId="wf-1"
          onImportReviewResult={async () => {}}
          onAcceptReviewResult={async () => {}}
          exportsData={{
            workflow_run_id: "wf-1",
            project_id: "proj-1",
            status: "completed",
            export_version: 1,
            available_export_versions: [1],
            export_manifest: null,
            review_package_exists: true,
            review_package_path:
              "workflows/wf-1/07_packaging/v1/08_chatgpt_review/chatgpt_review_package.zip",
            review_package_checksum: "abc123",
            review_state: "review_result_imported_unverified",
            latest_review_result: {
              review_result_id: "rev-res-1",
              export_version: 1,
              review_package_path:
                "workflows/wf-1/07_packaging/v1/08_chatgpt_review/chatgpt_review_package.zip",
              imported_at: "2026-12-02T00:00:00Z",
              verified_by_operator: false,
              accepted: false,
              review_state: "review_result_imported_unverified",
              commercial_ready: false,
              release_ready: false,
              result: {
                workflow_id: "wf-1",
                dataset_name: "DemoQA",
                review_status: "approved",
                findings: [],
                severity: "info",
                affected_record_ids: [],
                recommended_actions: [],
                reviewer_type: "chatgpt_independent",
                reviewed_at: "2026-12-02T00:00:00Z",
                review_package_checksum: "a".repeat(64),
                review_performed: true,
              },
            },
            latest_acceptance: null,
            review_history: [],
            artifacts: [],
          }}
        />
        <ArtifactExplorerPanel
          loading={false}
          artifacts={[
            {
              id: "art-1",
              project_id: "proj-1",
              workflow_run_id: "wf-1",
              artifact_type: "packaging",
              artifact_format: "jsonl",
              relative_path: "07_packaging/jsonl/dataset.jsonl",
              filename: "dataset.jsonl",
              mime_type: "application/x-ndjson",
              file_size: 512,
              sha256_checksum: "deadbeef12345678",
              record_count: 4,
              summary_metadata: {},
              version: 1,
              created_at: "2026-12-02T00:00:00Z",
              updated_at: "2026-12-02T00:00:00Z",
            },
          ]}
        />
      </div>
    );

    expect(screen.getByText(/passed_with_warnings/i)).toBeInTheDocument();
    expect(screen.getByText(/QUALITY_PROVENANCE_COMPLETENESS/i)).toBeInTheDocument();
    expect(screen.getByText(/model_accuracy/i)).toBeInTheDocument();
    expect(screen.getByText(/commercial_ready=false/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Review Result Imported \(Unverified/i)
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Explicit Operator Acceptance Required/i)
    ).toBeInTheDocument();
    expect(screen.getByText(/Export Version: v1/i)).toBeInTheDocument();
    expect(screen.getByText(/wf=wf-1/i)).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /Download/i })).toHaveLength(2);
  });
});
