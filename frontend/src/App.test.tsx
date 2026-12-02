import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App";

function mockFetch(routes: Record<string, unknown>, failProjects = false) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = init?.method ?? "GET";

    if (url.endsWith("/api/v1/system/health")) {
      return {
        ok: true,
        json: async () => routes.systemHealth,
      } as Response;
    }
    if (url.includes("/api/v1/projects") && method === "GET" && !url.includes("/specifications") && !url.includes("/storage")) {
      if (failProjects) {
        return {
          ok: false,
          status: 500,
          json: async () => ({ detail: "Database offline" }),
        } as Response;
      }
      return {
        ok: true,
        json: async () => routes.projects,
      } as Response;
    }
    if (url.endsWith("/api/v1/projects") && method === "POST") {
      return {
        ok: true,
        json: async () => routes.createdProject,
      } as Response;
    }
    if (url.includes("/specifications")) {
      return {
        ok: true,
        json: async () => routes.specifications ?? [],
      } as Response;
    }
    if (url.includes("/storage")) {
      return {
        ok: true,
        json: async () => routes.storage,
      } as Response;
    }
    if (url.endsWith("/api/v1/llm/providers")) {
      return {
        ok: true,
        json: async () => routes.providers,
      } as Response;
    }
    return {
      ok: true,
      json: async () => ({}),
    } as Response;
  });
}

describe("App Phase 1 Dashboard", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("renders projects, specifications, storage, and provider status", async () => {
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
      })
    );

    render(<App />);
    expect(
      screen.getByRole("heading", { name: /Autonomous Dataset Builder/i })
    ).toBeInTheDocument();
    expect(await screen.findByText("Projects (1)")).toBeInTheDocument();
    expect(await screen.findByText(/v1 — ClimateQA/i)).toBeInTheDocument();
    expect(await screen.findByText("OPENROUTER")).toBeInTheDocument();
    expect(await screen.findByText("/tmp/projects/climate-qa")).toBeInTheDocument();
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
        },
        true
      )
    );

    render(<App />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/Database offline/i);
  });
});
