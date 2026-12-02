import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { AdminAccessPanel } from "./components/AdminAccessPanel";
import { apiClient } from "./api/client";
import type { AuthSession, AuthUser } from "./types/api";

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
    listAcquisitionProviders: vi.fn(),
    listAcquisitionRuns: vi.fn(),
    listAcquiredItems: vi.fn(),
    listReviewCases: vi.fn(),
    listReleases: vi.fn(),
    listUsers: vi.fn(),
    createUser: vi.fn(),
    listProjectMemberships: vi.fn(),
    assignProjectMembership: vi.fn(),
    removeProjectMembership: vi.fn(),
  },
}));

const mockedClient = vi.mocked(apiClient);

const adminUser: AuthUser = {
  id: "u-1",
  username: "rootadmin",
  email: "root@example.com",
  display_name: "Root Admin",
  system_role: "ADMIN",
  is_active: true,
  must_reset_password: false,
  created_at: "2026-12-02T00:00:00Z",
};

const adminSession: AuthSession = {
  user: adminUser,
  csrf_token: "csrf-1",
  expires_at: "2026-12-03T00:00:00Z",
};

describe("Phase 7 Auth & Admin UI", () => {
  beforeEach(() => {
    vi.clearAllMocks();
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
      items: [],
      total: 0,
      page: 1,
      page_size: 20,
    });
    mockedClient.listLLMProviders.mockResolvedValue({ providers: [] });
    mockedClient.listAgents.mockResolvedValue([]);
    mockedClient.listUsers.mockResolvedValue([adminUser]);
    mockedClient.listProjectMemberships.mockResolvedValue([]);
  });

  it("shows login screen when unauthenticated, logs in, and logs out", async () => {
    mockedClient.getMe.mockRejectedValue(new Error("Authentication required."));
    mockedClient.login.mockResolvedValue(adminSession);
    mockedClient.logout.mockResolvedValue(undefined);

    render(<App />);

    expect(await screen.findByText("ADB — Sign In")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Username or Email"), {
      target: { value: "rootadmin" },
    });
    fireEvent.change(screen.getByLabelText("Password"), {
      target: { value: "RootPassword123!" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sign In" }));

    expect(await screen.findByText(/rootadmin \(ADMIN\)/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Sign Out" }));
    expect(await screen.findByText("ADB — Sign In")).toBeInTheDocument();
  });

  it("allows admin to create users and assign project memberships", async () => {
    mockedClient.createUser.mockResolvedValue({
      ...adminUser,
      id: "u-2",
      username: "rev1",
      email: "rev1@example.com",
      system_role: "USER",
    });
    mockedClient.assignProjectMembership.mockResolvedValue({
      id: "m-1",
      project_id: "proj-1",
      user_id: "u-2",
      username: "rev1",
      email: "rev1@example.com",
      display_name: "rev1",
      role: "REVIEWER",
      created_at: "2026-12-02T00:00:00Z",
    });

    render(<AdminAccessPanel currentUser={adminUser} selectedProjectId="proj-1" />);

    expect(await screen.findByText(/System Users \(1\)/)).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("New Username"), {
      target: { value: "rev1" },
    });
    fireEvent.change(screen.getByLabelText("New Email"), {
      target: { value: "rev1@example.com" },
    });
    fireEvent.change(screen.getByLabelText("New Password"), {
      target: { value: "ReviewerPass123!" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create User" }));

    await waitFor(() =>
      expect(mockedClient.createUser).toHaveBeenCalledWith({
        username: "rev1",
        email: "rev1@example.com",
        password: "ReviewerPass123!",
        system_role: "USER",
      })
    );

    fireEvent.change(screen.getByLabelText("Member User ID"), {
      target: { value: "u-2" },
    });
    fireEvent.change(screen.getByLabelText("Project Role"), {
      target: { value: "REVIEWER" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Assign Member" }));

    await waitFor(() =>
      expect(mockedClient.assignProjectMembership).toHaveBeenCalledWith("proj-1", {
        user_id: "u-2",
        role: "REVIEWER",
      })
    );
  });

  it("forces password change on session restoration until password is updated", async () => {
    const resetUser: AuthUser = {
      ...adminUser,
      id: "u-3",
      username: "alice",
      email: "alice@example.com",
      system_role: "USER",
      must_reset_password: true,
    };
    const clearedUser: AuthUser = { ...resetUser, must_reset_password: false };

    mockedClient.getMe.mockResolvedValue({
      user: resetUser,
      csrf_token: "csrf-reset",
      expires_at: "2026-12-03T00:00:00Z",
    });
    mockedClient.changePassword.mockResolvedValue({
      user: clearedUser,
      csrf_token: "csrf-reset",
      expires_at: "2026-12-03T00:00:00Z",
    });

    render(<App />);

    expect(
      await screen.findByText("Password Change Required")
    ).toBeInTheDocument();
    expect(mockedClient.listProjects).not.toHaveBeenCalled();

    fireEvent.change(screen.getByLabelText("Current Password"), {
      target: { value: "TempPassword123!" },
    });
    fireEvent.change(screen.getByLabelText("New Password"), {
      target: { value: "AliceNewPassword123!" },
    });
    fireEvent.change(screen.getByLabelText("Confirm New Password"), {
      target: { value: "AliceNewPassword123!" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Update Password" }));

    await waitFor(() =>
      expect(mockedClient.changePassword).toHaveBeenCalledWith(
        "TempPassword123!",
        "AliceNewPassword123!"
      )
    );
    expect(
      await screen.findByText("Autonomous Dataset Builder")
    ).toBeInTheDocument();
    expect(mockedClient.listProjects).toHaveBeenCalled();
  });
});

