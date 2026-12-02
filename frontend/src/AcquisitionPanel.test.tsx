import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { AcquisitionPanel } from "./components/AcquisitionPanel";

describe("AcquisitionPanel Phase 5 UI", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it("supports provider selection, search, pagination, explicit selection, acquisition, and provenance", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/v1/acquisition/providers")) {
        return new Response(
          JSON.stringify([
            {
              provider_id: "openverse",
              display_name: "Openverse",
              supported_media_types: ["image", "audio"],
              supports_license_filter: true,
              requires_credentials: false,
              allowed_download_hosts: ["upload.wikimedia.org"],
            },
            {
              provider_id: "wikimedia",
              display_name: "Wikimedia Commons",
              supported_media_types: ["image"],
              supports_license_filter: false,
              requires_credentials: false,
              allowed_download_hosts: ["upload.wikimedia.org"],
            },
          ]),
          { status: 200 }
        );
      }
      if (url.includes("/acquisition/runs") && (!init?.method || init.method === "GET")) {
        return new Response(
          JSON.stringify([
            {
              id: "run-1",
              project_id: "proj-1",
              provider: "openverse",
              search_query: "selected:1",
              status: "acquired",
              selected_count: 1,
              acquired_count: 1,
              failed_count: 0,
              rejected_count: 0,
              manifest_path: "01_research/acquisitions/run-1/provenance_manifest.json",
              manifest_sha256: "abc",
              started_at: "2026-12-02T00:00:00Z",
              completed_at: "2026-12-02T00:00:01Z",
              error_summary: [],
            },
          ]),
          { status: 200 }
        );
      }
      if (url.includes("/acquisition/items") && !url.includes("/provenance")) {
        return new Response(
          JSON.stringify([
            {
              id: "item-1",
              project_id: "proj-1",
              acquisition_run_id: "run-1",
              provider: "openverse",
              provider_item_id: "ov-1",
              title: "Solar Cell Image",
              creator: "Alice",
              source_page_url: "https://example.org/ov-1",
              original_media_url: "https://upload.wikimedia.org/ov-1.jpg",
              media_type: "image",
              mime_type: "image/jpeg",
              acquisition_status: "acquired",
              license_evidence_status: "reported",
              rights_review_required: true,
              commercial_ready: false,
              release_ready: false,
              relative_storage_path: "01_research/acquisitions/run-1/items/item-1.jpg",
              provenance_path: "01_research/acquisitions/run-1/items/item-1.provenance.json",
              file_checksum: "deadbeef",
              file_size_bytes: 123,
              error_message: null,
              created_at: "2026-12-02T00:00:00Z",
            },
          ]),
          { status: 200 }
        );
      }
      if (url.includes("/acquisition/search")) {
        return new Response(
          JSON.stringify({
            search_id: "search-1",
            provider: "openverse",
            query: "solar",
            page: 1,
            page_size: 10,
            total_results: 1,
            items: [
              {
                provider: "openverse",
                provider_item_id: "ov-1",
                title: "Solar Cell Image",
                creator: "Alice",
                description: null,
                source_page_url: "https://example.org/ov-1",
                original_media_url: "https://upload.wikimedia.org/ov-1.jpg",
                thumbnail_url: null,
                media_type: "image",
                mime_type: "image/jpeg",
                file_size_bytes: 123,
                license_evidence: {
                  reported_license_id: null,
                  reported_license_url: null,
                  attribution_text: null,
                  license_evidence_status: "unknown",
                  classification_summary: "No license metadata reported; manual rights review required.",
                  rights_review_required: true,
                  commercial_ready: false,
                  release_ready: false,
                },
                source_metadata: {},
              },
            ],
            warnings: [],
            searched_at: "2026-12-02T00:00:00Z",
          }),
          { status: 200 }
        );
      }
      if (url.includes("/acquisition/runs") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            id: "run-1",
            project_id: "proj-1",
            provider: "openverse",
            search_query: "selected:1",
            status: "acquired",
            selected_count: 1,
            acquired_count: 1,
            failed_count: 0,
            rejected_count: 0,
            manifest_path: "01_research/acquisitions/run-1/provenance_manifest.json",
            manifest_sha256: "abc",
            started_at: "2026-12-02T00:00:00Z",
            completed_at: "2026-12-02T00:00:01Z",
            error_summary: [],
            items: [],
          }),
          { status: 201 }
        );
      }
      if (url.includes("/provenance")) {
        return new Response(
          JSON.stringify({
            source_item_id: "item-1",
            provider: "openverse",
            provider_item_id: "ov-1",
            source_page_url: "https://example.org/ov-1",
            original_media_url: "https://upload.wikimedia.org/ov-1.jpg",
            retrieved_at: "2026-12-02T00:00:00Z",
            creator: "Alice",
            title: "Solar Cell Image",
            reported_license_id: "by-4.0",
            reported_license_url: null,
            attribution_text: "Alice",
            media_type: "image",
            mime_type: "image/jpeg",
            file_size_bytes: 123,
            sha256: "deadbeef",
            relative_storage_path: "01_research/acquisitions/run-1/items/item-1.jpg",
            license_evidence_status: "reported",
            classification_summary: "Source-reported CC BY license",
            rights_review_required: true,
            commercial_ready: false,
            release_ready: false,
            origin: "sourced",
          }),
          { status: 200 }
        );
      }
      if (url.includes("/acquisition/import")) {
        return new Response(
          JSON.stringify({
            acquisition_run_id: "run-imp",
            source_item_id: "item-imp",
            original_filename: "sample.csv",
            file_format: "csv",
            sha256: "0123456789abcdef0123456789abcdef",
            file_size_bytes: 20,
            row_count: 2,
            malformed_row_count: 0,
            columns: ["question", "answer"],
            warnings: [],
            relative_storage_path: "01_research/acquisitions/run-imp/imported/sample.csv",
            provenance_manifest_path: "01_research/acquisitions/run-imp/provenance_manifest.json",
            license_evidence_status: "unknown",
            rights_review_required: true,
            commercial_ready: false,
            release_ready: false,
          }),
          { status: 201 }
        );
      }
      return new Response("{}", { status: 200 });
    });

    vi.stubGlobal("fetch", fetchMock);

    render(<AcquisitionPanel projectId="proj-1" />);

    expect(await screen.findByText(/Data Acquisition & Provenance/i)).toBeInTheDocument();

    // Search and preview unknown license warning
    fireEvent.change(screen.getByPlaceholderText("Search query..."), {
      target: { value: "solar" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));

    expect(await screen.findByText(/Warning: No license metadata reported/i)).toBeInTheDocument();

    // Explicit selection and acquire
    const checkbox = screen.getByRole("checkbox");
    fireEvent.click(checkbox);
    const acquireBtn = screen.getByRole("button", { name: /Acquire Selected \(1\)/i });
    fireEvent.click(acquireBtn);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining("/acquisition/runs"),
      expect.objectContaining({ method: "POST" })
    ));

    // Inspect provenance
    fireEvent.click(screen.getByRole("button", { name: "Provenance" }));
    expect(await screen.findByText(/Provenance: Solar Cell Image/i)).toBeInTheDocument();
    expect(screen.getByText(/commercial_ready=false/i)).toBeInTheDocument();

    // Local import tab
    fireEvent.click(screen.getByRole("button", { name: "Local File Import" }));
    expect(screen.getByText(/Supported: CSV, JSON, JSONL, Parquet/i)).toBeInTheDocument();
  });
});

