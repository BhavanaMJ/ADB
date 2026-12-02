import { useState } from "react";
import { apiClient } from "../api/client";
import type { AuthSession } from "../types/api";

interface AuthLoginScreenProps {
  expiredMessage?: string | null;
  onAuthenticated: (session: AuthSession) => void;
}

export function AuthLoginScreen({
  expiredMessage,
  onAuthenticated,
}: AuthLoginScreenProps) {
  const [identifier, setIdentifier] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setError(null);
    try {
      const session = await apiClient.login(identifier.trim(), password);
      onAuthenticated(session);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Authentication failed."
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex items-center justify-center p-4">
      <div className="w-full max-w-md rounded-xl border border-slate-800 bg-slate-900/80 p-6 space-y-5 shadow-xl">
        <div>
          <h1 className="text-xl font-semibold text-white">
            ADB — Sign In
          </h1>
          <p className="mt-1 text-xs text-slate-400">
            Local-first dataset engineering platform. Authenticate with your
            local ADB account.
          </p>
        </div>

        {expiredMessage && (
          <div
            role="status"
            className="rounded-lg border border-amber-500/40 bg-amber-950/30 px-3 py-2 text-xs text-amber-200"
          >
            {expiredMessage}
          </div>
        )}

        {error && (
          <div
            role="alert"
            className="rounded-lg border border-rose-500/40 bg-rose-950/40 px-3 py-2 text-xs text-rose-200"
          >
            {error}
          </div>
        )}

        <form onSubmit={handleSubmit} className="space-y-4">
          <label className="block text-xs text-slate-300 space-y-1">
            <span>Username or Email</span>
            <input
              type="text"
              aria-label="Username or Email"
              required
              value={identifier}
              onChange={(e) => setIdentifier(e.target.value)}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
              placeholder="admin"
            />
          </label>
          <label className="block text-xs text-slate-300 space-y-1">
            <span>Password</span>
            <input
              type="password"
              aria-label="Password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className="w-full rounded-md border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
            />
          </label>
          <button
            type="submit"
            disabled={submitting}
            className="w-full rounded-md bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
          >
            {submitting ? "Signing in..." : "Sign In"}
          </button>
        </form>
      </div>
    </div>
  );
}

