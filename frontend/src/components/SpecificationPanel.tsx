import { useState, type FormEvent } from "react";
import type { DatasetSpecCreateInput, DatasetSpecification } from "../types/api";

interface SpecificationPanelProps {
  specifications: DatasetSpecification[];
  loading: boolean;
  onCreateSpec: (input: DatasetSpecCreateInput) => Promise<void>;
}

export function SpecificationPanel({
  specifications,
  loading,
  onCreateSpec,
}: SpecificationPanelProps) {
  const [datasetName, setDatasetName] = useState("");
  const [datasetType, setDatasetType] = useState("qa-pairs");
  const [description, setDescription] = useState("");
  const [targetSize, setTargetSize] = useState("100");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!datasetName.trim() || !datasetType.trim() || !description.trim()) {
      setError("Dataset name, type, and description are required.");
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const parsedSize = Number.parseInt(targetSize, 10);
      await onCreateSpec({
        dataset_name: datasetName.trim(),
        dataset_type: datasetType.trim(),
        description: description.trim(),
        target_size: Number.isFinite(parsedSize) && parsedSize > 0 ? parsedSize : undefined,
        schema_definition: { fields: ["instruction", "response"] },
      });
      setDatasetName("");
      setDescription("");
    } catch (err: unknown) {
      setError(
        err instanceof Error ? err.message : "Failed to save specification"
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-4">
      <h3 className="text-sm font-semibold uppercase tracking-wider text-slate-300">
        Dataset Specifications ({specifications.length})
      </h3>

      <form onSubmit={handleSubmit} className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        {error && (
          <div className="sm:col-span-2 rounded-lg border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-300">
            {error}
          </div>
        )}
        <input
          type="text"
          value={datasetName}
          onChange={(e) => setDatasetName(e.target.value)}
          placeholder="Dataset name"
          className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder-slate-500"
        />
        <div className="flex gap-2">
          <input
            type="text"
            value={datasetType}
            onChange={(e) => setDatasetType(e.target.value)}
            placeholder="Dataset type"
            className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder-slate-500"
          />
          <input
            type="number"
            min={1}
            value={targetSize}
            onChange={(e) => setTargetSize(e.target.value)}
            placeholder="Size"
            className="w-24 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white"
          />
        </div>
        <textarea
          rows={2}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="Specification description and acceptance goals"
          className="sm:col-span-2 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white placeholder-slate-500"
        />
        <button
          type="submit"
          disabled={submitting}
          className="sm:col-span-2 rounded-lg bg-slate-800 hover:bg-slate-700 px-4 py-2 text-xs font-medium text-white disabled:opacity-50"
        >
          {submitting ? "Saving version..." : "Add Specification Version"}
        </button>
      </form>

      {loading ? (
        <p className="text-xs text-slate-400">Loading specifications...</p>
      ) : specifications.length === 0 ? (
        <p className="text-xs text-slate-400">
          No specification versions created yet.
        </p>
      ) : (
        <ul className="space-y-2">
          {specifications.map((spec) => (
            <li
              key={spec.id}
              className="rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs"
            >
              <div className="flex items-center justify-between">
                <span className="font-semibold text-white">
                  v{spec.version} — {spec.dataset_name}
                </span>
                <span className="text-slate-400">
                  {spec.dataset_type}
                  {spec.target_size ? ` · ${spec.target_size} rows` : ""}
                </span>
              </div>
              <p className="mt-1 text-slate-300">{spec.description}</p>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
