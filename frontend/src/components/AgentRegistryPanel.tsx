import type { AgentDescriptor } from "../types/api";

interface AgentRegistryPanelProps {
  agents: AgentDescriptor[];
}

export function AgentRegistryPanel({ agents }: AgentRegistryPanelProps) {
  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-3">
      <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
        Registered Agents ({agents.length})
      </h2>

      {agents.length === 0 ? (
        <p className="text-xs text-slate-400">No agents registered.</p>
      ) : (
        <ul className="space-y-2">
          {agents.map((agent) => (
            <li
              key={agent.agent_name}
              className="rounded-lg border border-slate-800 bg-slate-950/70 p-2.5 text-xs"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono font-semibold text-indigo-300">
                  {agent.agent_name}
                </span>
                <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                  {agent.uses_llm ? "LLM" : "Python"} ·{" "}
                  {agent.prompt_version ?? "v1"}
                </span>
              </div>
              <p className="mt-1 text-slate-400">{agent.description}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
