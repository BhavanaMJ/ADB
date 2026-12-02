import type { LLMProviderSummary, ProviderHealth } from "../types/api";

interface ProviderStatusPanelProps {
  providers: LLMProviderSummary[];
  health: ProviderHealth[];
  checking: boolean;
  onRefreshHealth: () => Promise<void>;
}

export function ProviderStatusPanel({
  providers,
  health,
  checking,
  onRefreshHealth,
}: ProviderStatusPanelProps) {
  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-3">
      <div className="flex items-center justify-between">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
          AI Providers
        </h2>
        <button
          type="button"
          onClick={() => void onRefreshHealth()}
          disabled={checking}
          className="rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-300 hover:border-slate-500 disabled:opacity-50"
        >
          {checking ? "Checking..." : "Check Health"}
        </button>
      </div>

      {providers.length === 0 ? (
        <p className="text-xs text-slate-400">No provider metadata loaded.</p>
      ) : (
        <ul className="space-y-2">
          {providers.map((provider) => {
            const h = health.find((item) => item.provider === provider.provider);
            const badgeColor = h?.available
              ? "text-emerald-400 bg-emerald-500/10 border-emerald-500/30"
              : h?.status === "unconfigured"
              ? "text-slate-300 bg-slate-800 border-slate-700"
              : "text-amber-300 bg-amber-500/10 border-amber-500/30";

            return (
              <li
                key={provider.provider}
                className="rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs space-y-1"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-white">
                    {provider.provider}
                  </span>
                  <span className={`rounded border px-2 py-0.5 text-[11px] ${badgeColor}`}>
                    {h ? h.status : provider.configured ? "configured" : "unconfigured"}
                  </span>
                </div>
                <p className="text-slate-400">
                  Paid API: {provider.paid_api_enabled ? "Enabled" : "Disabled"} ·{" "}
                  {provider.free_only ? "Free-only" : "All tiers"}
                </p>
                {h && <p className="text-slate-300">{h.message}</p>}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
