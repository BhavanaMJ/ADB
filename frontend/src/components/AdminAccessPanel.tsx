import { useCallback, useEffect, useState } from "react";
import { apiClient } from "../api/client";
import type {
  AuthUser,
  ProjectMembership,
  ProjectRole,
  SystemRole,
} from "../types/api";

interface AdminAccessPanelProps {
  currentUser: AuthUser;
  selectedProjectId: string | null;
}

export function AdminAccessPanel({
  currentUser,
  selectedProjectId,
}: AdminAccessPanelProps) {
  const isAdmin = currentUser.system_role === "ADMIN";
  const [users, setUsers] = useState<AuthUser[]>([]);
  const [memberships, setMemberships] = useState<ProjectMembership[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Create user form (ADMIN)
  const [username, setUsername] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [systemRole, setSystemRole] = useState<SystemRole>("USER");

  // Assign membership form (ADMIN or PROJECT_OWNER)
  const [memberUserId, setMemberUserId] = useState("");
  const [memberRole, setMemberRole] = useState<ProjectRole>("CONTRIBUTOR");

  const loadAccessData = useCallback(async () => {
    setError(null);
    if (isAdmin) {
      try {
        const list = await apiClient.listUsers();
        setUsers(Array.isArray(list) ? list : []);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load users.");
      }
    }
    if (selectedProjectId) {
      try {
        const mList = await apiClient.listProjectMemberships(selectedProjectId);
        setMemberships(Array.isArray(mList) ? mList : []);
      } catch {
        // Non-owners cannot view membership management list
        setMemberships([]);
      }
    } else {
      setMemberships([]);
    }
  }, [isAdmin, selectedProjectId]);

  useEffect(() => {
    void loadAccessData();
  }, [loadAccessData]);

  const handleCreateUser = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setNotice(null);
    try {
      const created = await apiClient.createUser({
        username: username.trim(),
        email: email.trim(),
        password,
        system_role: systemRole,
      });
      setUsername("");
      setEmail("");
      setPassword("");
      setNotice(`Created user ${created.username} (${created.system_role}).`);
      await loadAccessData();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create user.");
    }
  };

  const handleAssignMembership = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedProjectId || !memberUserId.trim()) return;
    setError(null);
    setNotice(null);
    try {
      const assigned = await apiClient.assignProjectMembership(
        selectedProjectId,
        {
          user_id: memberUserId.trim(),
          role: memberRole,
        }
      );
      setNotice(`Assigned ${assigned.username} as ${assigned.role}.`);
      await loadAccessData();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to assign membership."
      );
    }
  };

  const handleRemoveMembership = async (userId: string) => {
    if (!selectedProjectId) return;
    setError(null);
    try {
      await apiClient.removeProjectMembership(selectedProjectId, userId);
      await loadAccessData();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to remove membership."
      );
    }
  };

  if (!isAdmin && !selectedProjectId) {
    return null;
  }

  return (
    <section
      aria-label="Identity and Access Control"
      className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-4"
    >
      <h2 className="text-base font-semibold text-white">
        Users &amp; Project Access Control
      </h2>

      {error && (
        <div
          role="alert"
          className="rounded border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-200"
        >
          {error}
        </div>
      )}
      {notice && (
        <div className="rounded border border-emerald-500/40 bg-emerald-950/30 px-3 py-2 text-xs text-emerald-200">
          {notice}
        </div>
      )}

      {isAdmin && (
        <div className="space-y-3 border-b border-slate-800 pb-4">
          <h3 className="text-xs font-medium uppercase tracking-wider text-slate-400">
            System Users ({users.length})
          </h3>
          <form
            onSubmit={handleCreateUser}
            className="grid grid-cols-1 md:grid-cols-5 gap-2"
          >
            <input
              type="text"
              aria-label="New Username"
              placeholder="username"
              required
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
            />
            <input
              type="email"
              aria-label="New Email"
              placeholder="user@example.com"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
            />
            <input
              type="password"
              aria-label="New Password"
              placeholder="min 8 chars"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
            />
            <select
              aria-label="System Role"
              value={systemRole}
              onChange={(e) => setSystemRole(e.target.value as SystemRole)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
            >
              <option value="USER">USER</option>
              <option value="ADMIN">ADMIN</option>
            </select>
            <button
              type="submit"
              className="rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
            >
              Create User
            </button>
          </form>
          {users.length > 0 && (
            <div className="text-xs text-slate-300 space-y-1">
              {users.map((u) => (
                <div
                  key={u.id}
                  className="flex flex-wrap justify-between rounded bg-slate-950/60 px-2.5 py-1.5"
                >
                  <span>
                    <strong>{u.username}</strong> ({u.email}) — {u.system_role}
                  </span>
                  <span className="font-mono text-slate-400">{u.id}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {selectedProjectId && (
        <div className="space-y-2">
          <h3 className="text-xs font-medium uppercase tracking-wider text-slate-400">
            Project Memberships ({memberships.length})
          </h3>
          <form
            onSubmit={handleAssignMembership}
            className="grid grid-cols-1 md:grid-cols-3 gap-2"
          >
            <input
              type="text"
              aria-label="Member User ID"
              placeholder="Target User UUID"
              value={memberUserId}
              onChange={(e) => setMemberUserId(e.target.value)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
            />
            <select
              aria-label="Project Role"
              value={memberRole}
              onChange={(e) => setMemberRole(e.target.value as ProjectRole)}
              className="rounded border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
            >
              <option value="PROJECT_OWNER">PROJECT_OWNER</option>
              <option value="CONTRIBUTOR">CONTRIBUTOR</option>
              <option value="REVIEWER">REVIEWER</option>
              <option value="VIEWER">VIEWER</option>
            </select>
            <button
              type="submit"
              className="rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-500"
            >
              Assign Member
            </button>
          </form>
          {memberships.length > 0 && (
            <div className="text-xs text-slate-300 space-y-1">
              {memberships.map((m) => (
                <div
                  key={m.id}
                  className="flex items-center justify-between rounded bg-slate-950/60 px-2.5 py-1.5"
                >
                  <span>
                    <strong>{m.username}</strong> — {m.role}
                  </span>
                  <button
                    type="button"
                    onClick={() => void handleRemoveMembership(m.user_id)}
                    className="text-rose-400 hover:text-rose-300 underline"
                  >
                    Remove
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}

