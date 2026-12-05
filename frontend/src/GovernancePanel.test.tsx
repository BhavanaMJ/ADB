import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { GovernancePanel } from "./components/GovernancePanel";
import { apiClient } from "./api/client";
import type {
  AuditEventEntry,
  GateEvaluationResponse,
  ReleaseRecord,
  ReviewCase,
  VerifiedEvidenceBundle,
  WorkflowRun,
} from "./types/api";

vi.mock("./api/client", () => ({
  apiClient: {
    listReviewCases: vi.fn(),
    listReleases: vi.fn(),
    createReviewCase: vi.fn(),
    getReviewEvidence: vi.fn(),
    evaluateReleaseGates: vi.fn(),
    getReviewAuditHistory: vi.fn(),
    recordQualityDecision: vi.fn(),
    recordRightsDecisions: vi.fn(),
    recordChatGPTFindingDisposition: vi.fn(),
    approveRelease: vi.fn(),
    withdrawRelease: vi.fn(),
  },
}));

const mockedClient = vi.mocked(apiClient);

const sampleWorkflow: WorkflowRun = {
  id: "wf-11111111-1111-1111-1111-111111111111",
  project_id: "proj-1",
  specification_id: "spec-1",
  status: "completed",
  current_stage: "exporter",
  revision_count: 0,
  max_revisions: 2,
  clarification_request: null,
  cancellation_requested: false,
  output_summary: {},
  started_at: null,
  completed_at: null,
  warnings: [],
  errors: [],
  created_at: "2026-12-02T00:00:00Z",
  updated_at: "2026-12-02T00:00:00Z",
};

const baseCase: ReviewCase = {
  id: "rev-1111",
  project_id: "proj-1",
  workflow_run_id: sampleWorkflow.id,
  export_version: 1,
  export_digest: "abc123def456",
  manifest_checksum: "m-sha",
  dataset_checksum: "d-sha",
  review_package_checksum: null,
  intended_use: "commercial_use",
  review_status: "pending",
  quality_review_status: "pending",
  rights_review_status: "pending",
  overall_approval_status: "pending",
  assigned_reviewer: null,
  review_summary: {},
  blockers: ["[quality] Human quality review decision is still pending."],
  decisions: [],
  rights_reviews: [
    {
      id: "rr-1",
      review_case_id: "rev-1111",
      acquired_source_item_id: "src-1",
      provider: "openverse",
      provider_item_id: "ov-42",
      source_url: "https://openverse.org/42",
      recorded_creator: "Curator",
      reported_license: "CC-BY-4.0",
      license_evidence_status: "attributed_cc",
      commercial_use_decision: "pending",
      redistribution_decision: "pending",
      attribution_requirements: null,
      evidence_references: ["prov.json"],
      operator_id: null,
      rationale: null,
      reviewed_at: null,
    },
  ],
  created_at: "2026-12-02T00:00:00Z",
  updated_at: "2026-12-02T00:00:00Z",
  completed_at: null,
};

const baseEvidence: VerifiedEvidenceBundle = {
  project_id: "proj-1",
  project_slug: "proj-1",
  workflow_run_id: sampleWorkflow.id,
  export_version: 1,
  export_digest: "abc123def456",
  manifest_path: "workflows/wf/07_packaging/v1/export_manifest.json",
  manifest_checksum: "m-sha",
  dataset_checksum: "d-sha",
  review_package_checksum: null,
  integrity_verified: true,
  integrity_errors: [],
  missing_mandatory_reports: [],
  export_manifest: {},
  dataset_card_present: true,
  dataset_card_excerpt: "Card",
  schema_summary: {},
  validation_report: { valid: true },
  deduplication_report: null,
  benchmark_report: null,
  split_report: null,
  provenance_summary: {},
  acquired_sources: [
    {
      acquired_source_item_id: "src-1",
      provider: "openverse",
      provider_item_id: "ov-42",
      title: "Solar Panel",
      creator: "Curator",
      reported_license: "CC-BY-4.0",
      license_evidence_status: "attributed_cc",
      provenance_verified: true,
    },
  ],
  synthetic_only: false,
  synthetic_has_source_dependency: false,
  chatgpt_review_imported: null,
  chatgpt_review_acceptance: null,
};

const blockedGates: GateEvaluationResponse = {
  review_case_id: "rev-1111",
  project_id: "proj-1",
  workflow_run_id: sampleWorkflow.id,
  export_version: 1,
  export_digest: "abc123def456",
  intended_use: "commercial_use",
  release_eligible: false,
  blocking_reasons: ["[quality] Human quality review decision is still pending."],
  gates: [
    {
      gate_name: "quality",
      status: "needs_review",
      reasons: ["Human quality review decision is still pending."],
      evidence_references: [],
      export_version: 1,
      export_digest: "abc123def456",
      evaluated_at: "2026-12-02T00:00:00Z",
    },
  ],
  evaluated_at: "2026-12-02T00:00:00Z",
  disclaimer: "Internal governance only.",
};

const eligibleGates: GateEvaluationResponse = {
  ...blockedGates,
  release_eligible: true,
  blocking_reasons: [],
  gates: [
    {
      ...blockedGates.gates[0],
      status: "passed",
      reasons: ["Approved"],
    },
  ],
};

const sampleRelease: ReleaseRecord = {
  id: "rel-1",
  project_id: "proj-1",
  workflow_run_id: sampleWorkflow.id,
  review_case_id: "rev-1111",
  export_version: 1,
  export_digest: "abc123def456",
  intended_use: "commercial_use",
  release_decision: "approved",
  quality_gate_result: "passed",
  rights_gate_result: "passed",
  provenance_gate_result: "passed",
  gate_results: {},
  approval_evidence: {},
  operator_id: "reviewer-1",
  rationale: "Ready",
  snapshot_path: "workflows/wf/08_governance/releases/v1/release_commercial_use.json",
  snapshot_sha256: "f".repeat(64),
  snapshot_integrity_verified: true,
  snapshot_integrity_error: null,
  withdrawn_at: null,
  withdrawn_by: null,
  withdrawal_reason: null,
  created_at: "2026-12-02T00:00:00Z",
  disclaimer: "Internal governance only.",
};

const sampleAudit: AuditEventEntry[] = [
  {
    id: "aud-1",
    review_case_id: "rev-1111",
    release_record_id: null,
    event_type: "review_case_created",
    actor_id: "reviewer-1",
    previous_status: null,
    new_status: "pending",
    reason: "Created review case",
    evidence_references: [],
    request_id: null,
    created_at: "2026-12-02T00:00:00Z",
  },
];

describe("GovernancePanel Phase 6 UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockedClient.listReviewCases.mockResolvedValue([baseCase]);
    mockedClient.listReleases.mockResolvedValue([]);
    mockedClient.getReviewEvidence.mockResolvedValue(baseEvidence);
    mockedClient.evaluateReleaseGates.mockResolvedValue(blockedGates);
    mockedClient.getReviewAuditHistory.mockResolvedValue(sampleAudit);
  });

  it("renders review queue, blocks premature release, enforces quality rationale, and supports rights/approval/withdrawal/audit", async () => {
    render(
      <GovernancePanel
        projectId="proj-1"
        workflows={[sampleWorkflow]}
        activeWorkflowId={sampleWorkflow.id}
      />
    );

    expect(await screen.findByText(/v1 \(wf-11111\)/)).toBeInTheDocument();
    expect(await screen.findByText(/Release Blocked:/)).toBeInTheDocument();

    // Quality decision validation: rejected requires rationale
    fireEvent.click(screen.getByRole("tab", { name: "Quality Review" }));
    fireEvent.change(screen.getByLabelText("Quality Decision"), {
      target: { value: "rejected" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Submit Quality Decision" }));
    expect(
      await screen.findByText(/written rationale is required/i)
    ).toBeInTheDocument();

    // Separate commercial & redistribution rights decisions
    fireEvent.click(screen.getByRole("tab", { name: "Rights Review" }));
    fireEvent.change(screen.getByLabelText("Commercial Use ov-42"), {
      target: { value: "approved_with_conditions" },
    });
    fireEvent.change(screen.getByLabelText("Redistribution ov-42"), {
      target: { value: "restricted" },
    });
    fireEvent.change(screen.getByLabelText("Rights Rationale ov-42"), {
      target: { value: "Commercial allowed; redistribution restricted" },
    });
    mockedClient.recordRightsDecisions.mockResolvedValue({
      ...baseCase,
      rights_review_status: "restricted",
    });
    fireEvent.click(screen.getByRole("button", { name: "Save Rights for ov-42" }));
    await waitFor(() =>
      expect(mockedClient.recordRightsDecisions).toHaveBeenCalledWith("rev-1111", {
        operator_id: "reviewer-1",
        decisions: [
          {
            acquired_source_item_id: "src-1",
            commercial_use_decision: "approved_with_conditions",
            redistribution_decision: "restricted",
            attribution_requirements: null,
            rationale: "Commercial allowed; redistribution restricted",
          },
        ],
      })
    );

    // Release Gates: button disabled when blocked; enabled & calls backend when eligible
    fireEvent.click(screen.getByRole("tab", { name: "Release Gates" }));
    const approveBtn = screen.getByRole("button", {
      name: /Approve & Freeze Release Snapshot/i,
    });
    expect(approveBtn).toBeDisabled();

    // Switch mock to eligible gates + release record
    mockedClient.evaluateReleaseGates.mockResolvedValue(eligibleGates);
    mockedClient.approveRelease.mockResolvedValue(sampleRelease);
    mockedClient.listReleases.mockResolvedValue([sampleRelease]);
    fireEvent.click(screen.getByRole("button", { name: "Refresh Governance" }));
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: /Approve & Freeze Release Snapshot/i })
      ).not.toBeDisabled()
    );

    fireEvent.change(screen.getByLabelText("Release Approval Rationale"), {
      target: { value: "All gates verified" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Approve & Freeze Release Snapshot/i })
    );
    await waitFor(() =>
      expect(mockedClient.approveRelease).toHaveBeenCalledWith("rev-1111", {
        operator_id: "reviewer-1",
        rationale: "All gates verified",
        confirm_legal_disclaimer_acknowledged: true,
      })
    );

    // Withdrawal confirmation
    expect(await screen.findByText(/Release Records/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Withdraw Release" }));
    fireEvent.change(screen.getByLabelText("Withdrawal Reason"), {
      target: { value: "Recall" },
    });
    mockedClient.withdrawRelease.mockResolvedValue({
      ...sampleRelease,
      release_decision: "withdrawn",
    });
    fireEvent.click(screen.getByRole("button", { name: "Confirm Withdrawal" }));
    await waitFor(() =>
      expect(mockedClient.withdrawRelease).toHaveBeenCalledWith("rel-1", {
        operator_id: "reviewer-1",
        reason: "Recall",
      })
    );

    // Audit History tab
    fireEvent.click(screen.getByRole("tab", { name: "Audit History" }));
    expect(await screen.findByText("review_case_created")).toBeInTheDocument();
  });

  it("displays API error state when evidence loading fails", async () => {
    mockedClient.getReviewEvidence.mockRejectedValue(
      new Error("Corrupt manifest checksum")
    );
    render(
      <GovernancePanel
        projectId="proj-1"
        workflows={[sampleWorkflow]}
        activeWorkflowId={sampleWorkflow.id}
      />
    );
    expect(
      await screen.findByText("Corrupt manifest checksum")
    ).toBeInTheDocument();
  });

  it("records ChatGPT finding dispositions (Accept, Dismiss, Request Changes), prevents duplicate clicks, and updates UI without flickering", async () => {
    const evidenceWithFindings: VerifiedEvidenceBundle = {
      ...baseEvidence,
      chatgpt_review_imported: {
        result: {
          findings: [
            { severity: "warning", message: "Class imbalance in billing" },
            { severity: "info", message: "Check attribution string" },
          ],
        },
      },
    };
    mockedClient.getReviewEvidence.mockResolvedValue(evidenceWithFindings);

    let resolveAccept!: (value: ReviewCase) => void;
    mockedClient.recordChatGPTFindingDisposition.mockImplementationOnce(
      () =>
        new Promise<ReviewCase>((resolve) => {
          resolveAccept = resolve;
        })
    );

    render(
      <GovernancePanel
        projectId="proj-1"
        workflows={[sampleWorkflow]}
        activeWorkflowId={sampleWorkflow.id}
      />
    );

    await screen.findByText(/v1 \(wf-11111\)/);
    fireEvent.click(screen.getByRole("tab", { name: "ChatGPT Findings" }));
    expect(
      await screen.findByText("Class imbalance in billing")
    ).toBeInTheDocument();
    expect(screen.getByText("Check attribution string")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Finding Disposition Rationale"), {
      target: { value: "Verified in export sample" },
    });

    const acceptButtons = screen.getAllByRole("button", {
      name: "Accept Finding",
    });
    // Rapid double-click must only trigger 1 API call
    fireEvent.click(acceptButtons[0]);
    fireEvent.click(acceptButtons[0]);

    expect(mockedClient.recordChatGPTFindingDisposition).toHaveBeenCalledTimes(
      1
    );
    expect(mockedClient.recordChatGPTFindingDisposition).toHaveBeenCalledWith(
      "rev-1111",
      {
        operator_id: "reviewer-1",
        finding_index: 0,
        disposition: "accepted",
        rationale: "Verified in export sample",
      }
    );
    expect(
      screen.getByRole("button", { name: "Accepting..." })
    ).toBeDisabled();

    const acceptedCase: ReviewCase = {
      ...baseCase,
      decisions: [
        {
          id: "dec-0",
          review_case_id: "rev-1111",
          decision_category: "chatgpt_finding",
          decision: "accepted",
          operator_id: "reviewer-1",
          rationale: "Verified in export sample",
          evidence_references: ["finding:0"],
          export_version: 1,
          export_digest: "abc123def456",
          created_at: "2026-12-05T00:00:00Z",
        },
      ],
    };
    resolveAccept(acceptedCase);

    expect(
      await screen.findByText("Disposition: Accepted")
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Finding #1 disposition recorded \(accepted\)\./)
    ).toBeInTheDocument();
    // Tab content stayed mounted (no flicker back to loading) and other finding unchanged
    expect(screen.getByText("Check attribution string")).toBeInTheDocument();
    expect(screen.getAllByText(/Disposition:/)).toHaveLength(1);

    // Dismiss Finding on finding #1
    const dismissedCase: ReviewCase = {
      ...acceptedCase,
      decisions: [
        ...acceptedCase.decisions,
        {
          id: "dec-1",
          review_case_id: "rev-1111",
          decision_category: "chatgpt_finding",
          decision: "rejected",
          operator_id: "reviewer-1",
          rationale: "Not applicable",
          evidence_references: ["finding:1"],
          export_version: 1,
          export_digest: "abc123def456",
          created_at: "2026-12-05T00:01:00Z",
        },
      ],
    };
    mockedClient.recordChatGPTFindingDisposition.mockResolvedValueOnce(
      dismissedCase
    );
    fireEvent.change(screen.getByLabelText("Finding Disposition Rationale"), {
      target: { value: "Not applicable" },
    });
    const dismissButtons = screen.getAllByRole("button", {
      name: "Dismiss Finding",
    });
    fireEvent.click(dismissButtons[1]);
    expect(
      await screen.findByText("Disposition: Dismissed")
    ).toBeInTheDocument();

    // Request Changes on finding #0
    const changesCase: ReviewCase = {
      ...dismissedCase,
      decisions: [
        ...dismissedCase.decisions,
        {
          id: "dec-2",
          review_case_id: "rev-1111",
          decision_category: "chatgpt_finding",
          decision: "changes_requested",
          operator_id: "reviewer-1",
          rationale: "Rebalance classes",
          evidence_references: ["finding:0"],
          export_version: 1,
          export_digest: "abc123def456",
          created_at: "2026-12-05T00:02:00Z",
        },
      ],
    };
    mockedClient.recordChatGPTFindingDisposition.mockResolvedValueOnce(
      changesCase
    );
    fireEvent.change(screen.getByLabelText("Finding Disposition Rationale"), {
      target: { value: "Rebalance classes" },
    });
    const requestButtons = screen.getAllByRole("button", {
      name: "Request Changes",
    });
    fireEvent.click(requestButtons[0]);
    expect(
      await screen.findByText("Disposition: Changes Requested")
    ).toBeInTheDocument();
  });

  it("displays actionable error and preserves state when finding disposition fails", async () => {
    const evidenceWithFindings: VerifiedEvidenceBundle = {
      ...baseEvidence,
      chatgpt_review_imported: {
        result: {
          findings: [{ severity: "error", message: "Missing attribution" }],
        },
      },
    };
    mockedClient.getReviewEvidence.mockResolvedValue(evidenceWithFindings);
    mockedClient.recordChatGPTFindingDisposition.mockRejectedValueOnce(
      new Error("Insufficient permissions to record disposition")
    );

    render(
      <GovernancePanel
        projectId="proj-1"
        workflows={[sampleWorkflow]}
        activeWorkflowId={sampleWorkflow.id}
      />
    );

    await screen.findByText(/v1 \(wf-11111\)/);
    fireEvent.click(screen.getByRole("tab", { name: "ChatGPT Findings" }));
    expect(await screen.findByText("Missing attribution")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Finding Disposition Rationale"), {
      target: { value: "Attempt accept" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Accept Finding" }));

    expect(
      await screen.findByText("Insufficient permissions to record disposition")
    ).toBeInTheDocument();
    expect(screen.queryByText(/Disposition: Accepted/)).not.toBeInTheDocument();
    expect(screen.getByText("Missing attribution")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Accept Finding" })
    ).not.toBeDisabled();
  });
});
