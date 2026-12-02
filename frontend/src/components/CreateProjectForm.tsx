import { useState, type FormEvent } from "react";
import type { ProjectCreateInput } from "../types/api";

interface CreateProjectFormProps {
  onCreate: (input: ProjectCreateInput) => Promise<void>;
}

export function CreateProjectForm({ onCreate }: CreateProjectFormProps) {
  const [name, setName] = useState("");
  const [category, setCategory] = useState("instruction-tuning");
  const [description, setDescription] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!name.trim() || !category.trim()) {
      setError("Project name and category are required.");
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      await onCreate({
        name: name.trim(),
        category: category.trim(),
        description: description.trim() || undefined,
      });
      setName("");
      setDescription("");
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to create project");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form
      onSubmit={handleSubmit}
      className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-4"
    >
      <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
        Create Project
      </h2>

      {error && (
        <div
          role="alert"
          className="rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300"
        >
          {error}
        </div>
      )}

      <div>
        <label
          htmlFor="project-name"
          className="block text-xs font-medium text-slate-400"
        >
          Project Name
        </label>
        <input
          id="project-name"
          type="text"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="e.g. Medical QA Corpus"
          className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
        />
      </div>

      <div>
        <label
          htmlFor="project-category"
          className="block text-xs font-medium text-slate-400"
        >
          Category
        </label>
        <input
          id="project-category"
          type="text"
          value={category}
          onChange={(e) => setCategory(e.target.value)}
          placeholder="e.g. instruction-tuning"
          className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
        />
      </div>

      <div>
        <label
          htmlFor="project-description"
          className="block text-xs font-medium text-slate-400"
        >
          Description
        </label>
        <textarea
          id="project-description"
          rows={2}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="Optional project overview"
          className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder-slate-500 focus:border-indigo-500 focus:outline-none"
        />
      </div>

      <button
        type="submit"
        disabled={submitting}
        className="w-full rounded-lg bg-indigo-600 px-4 py-2 text-sm font-medium text-white hover:bg-indigo-500 disabled:opacity-50"
      >
        {submitting ? "Creating..." : "Create Project"}
      </button>
    </form>
  );
}
