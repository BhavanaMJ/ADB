# Storage Architecture

## 1. Overview

`app/storage/` provides a local-first, workspace-rooted filesystem abstraction (`StorageBackend` -> `LocalStorage` -> `StorageService`) that isolates all dataset artifacts under `Settings.resolved_projects_dir` (defaulting to `<ADB_WORKSPACE_ROOT>/projects`).

## 2. Project Workspace Layout

When a project is created, `LocalStorage.create_project_workspace(slug)` initializes:

```text
projects/{project_slug}/
├── 00_requirements/
├── 01_research/
├── 02_architecture/
├── 03_generation/
│   ├── batches/
│   └── rejected/
├── 04_quality/
├── 05_benchmark/
├── 06_audit/
├── 07_packaging/
├── 08_chatgpt_review/
├── 09_releases/
├── logs/
└── manifests/
```

## 3. Security & Integrity Controls

- **Slug Sanitization & Validation:** Slugs must match `^[a-z0-9]+(?:-[a-z0-9]+)*$` and cannot be reserved names (`_archived`, `.`, `..`).
- **Path Traversal Protection:** `PathManager.resolve_safe_path()` rejects absolute paths and verifies `resolved.relative_to(project_root)` for every operation.
- **Atomic Writes:** `save_file()` writes to a temporary file in the target directory, flushes/fsyncs, and atomically replaces via `os.replace()`. Existing files are protected unless `overwrite=True`.
- **Checksums:** SHA-256 hex digests are computed in streaming 64 KiB chunks.
- **Safe Deletion Policy:** `delete_project_workspace()` raises `WorkspaceDeletionNotConfirmedError` unless `confirm=True` or `archive=True` (moving to `projects/_archived/{slug}-{timestamp}`).
