import { useCallback, useEffect, useState } from "react";
import { apiClient } from "../api/client";
import type {
  AcquiredSourceItem,
  AcquisitionRunSummary,
  LocalImportReport,
  ProvenanceRecord,
  ProviderDescriptor,
  SourceSearchResult,
} from "../types/api";

interface AcquisitionPanelProps {
  projectId: string;
  onHistoryUpdated?: () => void;
}

function arrayBufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  for (let i = 0; i < bytes.byteLength; i += 1) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary);
}

export function AcquisitionPanel({
  projectId,
  onHistoryUpdated,
}: AcquisitionPanelProps) {
  const [providers, setProviders] = useState<ProviderDescriptor[]>([]);
  const [mode, setMode] = useState<"search" | "import">("search");
  const [providerId, setProviderId] = useState("openverse");
  const [query, setQuery] = useState("");
  const [mediaType, setMediaType] = useState("");
  const [licenseFilter, setLicenseFilter] = useState("");
  const [page, setPage] = useState(1);

  const [searching, setSearching] = useState(false);
  const [acquiring, setAcquiring] = useState(false);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [searchResult, setSearchResult] = useState<SourceSearchResult | null>(
    null
  );
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [runs, setRuns] = useState<AcquisitionRunSummary[]>([]);
  const [items, setItems] = useState<AcquiredSourceItem[]>([]);
  const [activeProvenance, setActiveProvenance] =
    useState<ProvenanceRecord | null>(null);

  const [importFile, setImportFile] = useState<File | null>(null);
  const [confirmOverwrite, setConfirmOverwrite] = useState(false);
  const [importReport, setImportReport] = useState<LocalImportReport | null>(
    null
  );

  const refreshHistory = useCallback(async () => {
    try {
      const [runsData, itemsData] = await Promise.all([
        apiClient.listAcquisitionRuns(projectId),
        apiClient.listAcquiredItems(projectId),
      ]);
      setRuns(Array.isArray(runsData) ? runsData : []);
      setItems(Array.isArray(itemsData) ? itemsData : []);
      onHistoryUpdated?.();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to load acquisition history"
      );
    }
  }, [projectId]);

  useEffect(() => {
    apiClient
      .listAcquisitionProviders()
      .then((list) => {
        setProviders(list);
        if (list.length > 0 && !list.some((p) => p.provider_id === providerId)) {
          setProviderId(list[0].provider_id);
        }
      })
      .catch(() => {
        // Provider list errors surface on search
      });
    refreshHistory();
  }, [projectId, refreshHistory, providerId]);

  const runSearch = async (targetPage: number) => {
    if (!query.trim()) {
      setError("Enter a search query.");
      return;
    }
    setError(null);
    setSearching(true);
    try {
      const res = await apiClient.searchAcquisitionSources(projectId, {
        provider: providerId,
        query: query.trim(),
        media_type: mediaType || undefined,
        license_filter: licenseFilter.trim() || undefined,
        page: targetPage,
        page_size: 10,
      });
      setSearchResult(res);
      setPage(targetPage);
      setSelectedIds([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Source search failed");
    } finally {
      setSearching(false);
    }
  };

  const toggleSelection = (id: string) => {
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]
    );
  };

  const handleAcquireSelected = async () => {
    if (!searchResult?.search_id || selectedIds.length === 0) {
      return;
    }
    setError(null);
    setAcquiring(true);
    try {
      await apiClient.acquireSelectedSources(projectId, {
        provider: searchResult.provider,
        search_id: searchResult.search_id,
        selected_provider_item_ids: selectedIds,
      });
      setSelectedIds([]);
      await refreshHistory();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Acquisition failed");
    } finally {
      setAcquiring(false);
    }
  };

  const handleImportSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!importFile) {
      setError("Choose a CSV, JSON, JSONL, or Parquet file to import.");
      return;
    }
    setError(null);
    setImporting(true);
    try {
      const buf = await importFile.arrayBuffer();
      const b64 = arrayBufferToBase64(buf);
      const report = await apiClient.importLocalDataset(projectId, {
        filename: importFile.name,
        content_base64: b64,
        confirm_overwrite: confirmOverwrite,
      });
      setImportReport(report);
      await refreshHistory();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Local import failed");
    } finally {
      setImporting(false);
    }
  };

  const handleInspectProvenance = async (itemId: string) => {
    setError(null);
    try {
      const prov = await apiClient.getItemProvenance(projectId, itemId);
      setActiveProvenance(prov);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to load provenance record"
      );
    }
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-base font-semibold text-white">
            Data Acquisition &amp; Provenance
          </h3>
          <p className="text-xs text-slate-400">
            Search Openverse or Wikimedia Commons, preview license evidence, or
            import local tabular files. Rights review remains required.
          </p>
        </div>
        <div className="flex gap-2">
          <button
            type="button"
            onClick={() => setMode("search")}
            className={`rounded-md px-3 py-1.5 text-xs font-medium ${
              mode === "search"
                ? "bg-indigo-600 text-white"
                : "bg-slate-800 text-slate-300"
            }`}
          >
            Source Discovery
          </button>
          <button
            type="button"
            onClick={() => setMode("import")}
            className={`rounded-md px-3 py-1.5 text-xs font-medium ${
              mode === "import"
                ? "bg-indigo-600 text-white"
                : "bg-slate-800 text-slate-300"
            }`}
          >
            Local File Import
          </button>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
          {error}
        </div>
      )}

      {mode === "search" ? (
        <div className="space-y-4">
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void runSearch(1);
            }}
            className="grid grid-cols-1 gap-2 sm:grid-cols-5"
          >
            <select
              aria-label="Source Provider"
              value={providerId}
              onChange={(e) => setProviderId(e.target.value)}
              className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
            >
              {(providers.length > 0
                ? providers
                : [
                    { provider_id: "openverse", display_name: "Openverse" },
                    {
                      provider_id: "wikimedia",
                      display_name: "Wikimedia Commons",
                    },
                  ]
              ).map((p) => (
                <option key={p.provider_id} value={p.provider_id}>
                  {p.display_name}
                </option>
              ))}
            </select>
            <input
              type="text"
              placeholder="Search query..."
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              className="sm:col-span-2 rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
            />
            <input
              type="text"
              placeholder="License filter (e.g. cc0, by)"
              value={licenseFilter}
              onChange={(e) => setLicenseFilter(e.target.value)}
              className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-white"
            />
            <div className="flex gap-2">
              <select
                aria-label="Media Type"
                value={mediaType}
                onChange={(e) => setMediaType(e.target.value)}
                className="w-full rounded-md border border-slate-700 bg-slate-950 px-2 py-1.5 text-xs text-white"
              >
                <option value="">All types</option>
                <option value="image">Image</option>
                <option value="audio">Audio</option>
              </select>
              <button
                type="submit"
                disabled={searching}
                className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
              >
                {searching ? "Searching..." : "Search"}
              </button>
            </div>
          </form>

          {searchResult && (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-300">
                <span>
                  {searchResult.items.length} preview result(s) (page {page})
                  {" · "}Selected: {selectedIds.length}
                </span>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={page <= 1 || searching}
                    onClick={() => void runSearch(page - 1)}
                    className="rounded border border-slate-700 px-2 py-1 disabled:opacity-40"
                  >
                    Prev
                  </button>
                  <button
                    type="button"
                    disabled={searching || searchResult.items.length === 0}
                    onClick={() => void runSearch(page + 1)}
                    className="rounded border border-slate-700 px-2 py-1 disabled:opacity-40"
                  >
                    Next
                  </button>
                  <button
                    type="button"
                    disabled={selectedIds.length === 0 || acquiring}
                    onClick={() => void handleAcquireSelected()}
                    className="rounded-md bg-emerald-600 px-3 py-1 font-medium text-white disabled:opacity-40"
                  >
                    {acquiring
                      ? "Acquiring..."
                      : `Acquire Selected (${selectedIds.length})`}
                  </button>
                </div>
              </div>

              <div className="space-y-2 max-h-72 overflow-y-auto pr-1">
                {searchResult.items.map((item) => {
                  const checked = selectedIds.includes(item.provider_item_id);
                  const licStatus =
                    item.license_evidence.license_evidence_status;
                  return (
                    <label
                      key={item.provider_item_id}
                      className="flex items-start gap-3 rounded-lg border border-slate-800 bg-slate-950/70 p-3 text-xs cursor-pointer"
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={() => toggleSelection(item.provider_item_id)}
                        className="mt-1"
                      />
                      <div className="flex-1 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-medium text-white">
                            {item.title}
                          </span>
                          <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] text-slate-300">
                            {item.provider} · {item.media_type}
                          </span>
                          <span
                            className={`rounded px-1.5 py-0.5 text-[10px] ${
                              licStatus === "reported"
                                ? "bg-sky-500/20 text-sky-300"
                                : "bg-amber-500/20 text-amber-300"
                            }`}
                          >
                            License: {item.license_evidence.reported_license_id ?? licStatus}
                          </span>
                        </div>
                        <div className="text-slate-400">
                          Creator: {item.creator ?? "Unknown"}
                          {item.source_page_url && (
                            <>
                              {" · "}
                              <a
                                href={item.source_page_url}
                                target="_blank"
                                rel="noreferrer"
                                className="text-indigo-400 underline"
                              >
                                Source Page
                              </a>
                            </>
                          )}
                        </div>
                        {licStatus !== "reported" && (
                          <div className="text-amber-300">
                            Warning: {item.license_evidence.classification_summary}
                          </div>
                        )}
                      </div>
                    </label>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      ) : (
        <form onSubmit={handleImportSubmit} className="space-y-3 text-xs">
          <div className="flex flex-wrap items-center gap-3">
            <input
              type="file"
              accept=".csv,.json,.jsonl,.parquet"
              onChange={(e) => setImportFile(e.target.files?.[0] ?? null)}
              className="text-slate-300"
            />
            <label className="flex items-center gap-1.5 text-slate-300">
              <input
                type="checkbox"
                checked={confirmOverwrite}
                onChange={(e) => setConfirmOverwrite(e.target.checked)}
              />
              Confirm new version if filename exists
            </label>
            <button
              type="submit"
              disabled={importing || !importFile}
              className="rounded-md bg-indigo-600 px-3 py-1.5 font-medium text-white disabled:opacity-40"
            >
              {importing ? "Importing..." : "Import Dataset"}
            </button>
          </div>
          <p className="text-slate-400">
            Supported: CSV, JSON, JSONL, Parquet (25 MiB / 50,000 rows max).
            Imported files default to <code>license_evidence_status=unknown</code>.
          </p>
          {importReport && (
            <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 p-3 text-emerald-200 space-y-1">
              <div className="font-medium">
                Imported {importReport.original_filename} ({importReport.file_format})
              </div>
              <div>
                Rows: {importReport.row_count} · Malformed:{" "}
                {importReport.malformed_row_count} · SHA-256:{" "}
                <code>{importReport.sha256.slice(0, 16)}…</code>
              </div>
              <div>Columns: {importReport.columns.join(", ")}</div>
            </div>
          )}
        </form>
      )}

      <div className="grid grid-cols-1 gap-4 pt-2 border-t border-slate-800 md:grid-cols-2">
        <div>
          <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400 mb-2">
            Acquisition Runs ({runs.length})
          </h4>
          {runs.length === 0 ? (
            <p className="text-xs text-slate-500">No acquisition runs yet.</p>
          ) : (
            <ul className="space-y-1.5 text-xs">
              {runs.slice(0, 5).map((r) => (
                <li
                  key={r.id}
                  className="rounded border border-slate-800 bg-slate-950/60 px-2.5 py-1.5 flex items-center justify-between"
                >
                  <span className="text-slate-200">
                    {r.provider} · {r.status}
                  </span>
                  <span className="text-slate-400">
                    {r.acquired_count}/{r.selected_count} acquired
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div>
          <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400 mb-2">
            Acquired Items ({items.length})
          </h4>
          {items.length === 0 ? (
            <p className="text-xs text-slate-500">No acquired items yet.</p>
          ) : (
            <ul className="space-y-1.5 text-xs">
              {items.slice(0, 5).map((it) => (
                <li
                  key={it.id}
                  className="rounded border border-slate-800 bg-slate-950/60 px-2.5 py-1.5 flex items-center justify-between gap-2"
                >
                  <span className="truncate text-slate-200">
                    {it.title} ({it.acquisition_status})
                  </span>
                  {it.provenance_path && (
                    <button
                      type="button"
                      onClick={() => void handleInspectProvenance(it.id)}
                      className="shrink-0 text-indigo-400 hover:underline"
                    >
                      Provenance
                    </button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>

      {activeProvenance && (
        <div className="rounded-lg border border-slate-700 bg-slate-950 p-3 text-xs space-y-1">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-white">
              Provenance: {activeProvenance.title}
            </span>
            <button
              type="button"
              onClick={() => setActiveProvenance(null)}
              className="text-slate-400 hover:text-white"
            >
              Close
            </button>
          </div>
          <div className="text-slate-300">
            Provider: {activeProvenance.provider} ({activeProvenance.provider_item_id}) · Origin:{" "}
            <code>{activeProvenance.origin}</code>
          </div>
          <div className="text-slate-300">
            SHA-256: <code>{activeProvenance.sha256}</code>
          </div>
          <div className="text-amber-300">
            License Status: {activeProvenance.license_evidence_status} ·{" "}
            {activeProvenance.classification_summary} (commercial_ready=
            {String(activeProvenance.commercial_ready)})
          </div>
        </div>
      )}
    </div>
  );
}
