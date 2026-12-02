import { useEffect, useState } from "react";

interface HealthStatus {
  status: string;
  service: string;
  version: string;
  environment: string;
}

const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL ?? "http://127.0.0.1:8000";

export function App() {
  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    fetch(`${API_BASE_URL}/health`)
      .then((res) => {
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        return res.json() as Promise<HealthStatus>;
      })
      .then((data) => {
        if (active) {
          setHealth(data);
          setError(null);
        }
      })
      .catch((err: unknown) => {
        if (active) {
          setError(err instanceof Error ? err.message : "Backend unreachable");
        }
      });
    return () => {
      active = false;
    };
  }, []);

  return (
    <main className="min-h-screen flex items-center justify-center p-6">
      <div className="max-w-xl w-full rounded-2xl border border-slate-800 bg-slate-900/70 p-8 shadow-xl">
        <div className="flex items-center justify-between gap-4">
          <div>
            <p className="text-xs font-semibold uppercase tracking-widest text-indigo-400">
              Phase 0 Foundation
            </p>
            <h1 className="mt-1 text-2xl font-bold text-white">
              Autonomous Dataset Builder
            </h1>
          </div>
          <span className="rounded-full bg-indigo-500/15 px-3 py-1 text-xs font-medium text-indigo-300 border border-indigo-500/30">
            v0.1.0
          </span>
        </div>

        <p className="mt-4 text-sm text-slate-300 leading-relaxed">
          Local-first, modular multi-agent dataset production platform.
        </p>

        <section className="mt-6 rounded-xl border border-slate-800 bg-slate-950/70 p-4">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-400">
            Backend Health
          </h2>
          {health ? (
            <div className="mt-2 flex items-center gap-2 text-sm text-emerald-400">
              <span className="h-2 w-2 rounded-full bg-emerald-400" />
              <span>
                Connected — {health.service} ({health.environment})
              </span>
            </div>
          ) : error ? (
            <div className="mt-2 flex items-center gap-2 text-sm text-amber-400">
              <span className="h-2 w-2 rounded-full bg-amber-400" />
              <span>Offline ({error})</span>
            </div>
          ) : (
            <p className="mt-2 text-sm text-slate-400">Checking...</p>
          )}
        </section>
      </div>
    </main>
  );
}

export default App;
