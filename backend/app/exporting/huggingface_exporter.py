"""Local Hugging Face-compatible dataset directory exporter."""

import json
from typing import Any

from app.exporting._immutable import save_immutable_bytes
from app.exporting.jsonl_exporter import JsonlExporter
from app.exporting.models import ExportedFileInfo
from app.registries import DatasetSchemaDefinition
from app.storage import StorageService


class HuggingFaceExporter:
    """Creates a local Hugging Face-compatible dataset directory without external uploads."""

    def __init__(self, *, jsonl_exporter: JsonlExporter | None = None) -> None:
        self._jsonl = jsonl_exporter or JsonlExporter()

    def export_directory(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        dataset_name: str,
        dataset_version: int,
        schema: DatasetSchemaDefinition,
        records: list[dict[str, Any]],
        dataset_card_markdown: str,
        provenance_summary: dict[str, Any],
        splits: dict[str, list[dict[str, Any]]] | None = None,
        base_dir: str = "07_packaging/huggingface",
        created_paths: list[str] | None = None,
    ) -> list[ExportedFileInfo]:
        """Export README.md, data/*.jsonl, dataset_info.json, schema.json, provenance.json."""
        exported: list[ExportedFileInfo] = []

        # 1. Dataset card README.md
        readme_meta, _ = save_immutable_bytes(
            storage=storage,
            project_slug=project_slug,
            relative_path=f"{base_dir}/README.md",
            data=dataset_card_markdown.encode("utf-8"),
            created_paths=created_paths,
        )
        exported.append(
            ExportedFileInfo(
                relative_path=readme_meta.relative_path,
                format="markdown",
                split="metadata",
                record_count=len(records),
                file_size=readme_meta.size_bytes,
                sha256_checksum=readme_meta.sha256,
                verified=True,
            )
        )

        # 2. Data JSONL files (data/train.jsonl, etc., or data/dataset.jsonl)
        if splits and any(k != "full" for k in splits):
            for split_name, split_rows in sorted(splits.items()):
                if split_name == "full":
                    continue
                exported.append(
                    self._jsonl.export_records(
                        storage=storage,
                        project_slug=project_slug,
                        records=split_rows,
                        relative_path=f"{base_dir}/data/{split_name}.jsonl",
                        split=split_name,
                        created_paths=created_paths,
                    )
                )
        else:
            exported.append(
                self._jsonl.export_records(
                    storage=storage,
                    project_slug=project_slug,
                    records=records,
                    relative_path=f"{base_dir}/data/dataset.jsonl",
                    split="full",
                    created_paths=created_paths,
                )
            )

        # 3. Schema JSON
        schema_meta, _ = save_immutable_bytes(
            storage=storage,
            project_slug=project_slug,
            relative_path=f"{base_dir}/schema.json",
            data=json.dumps(schema.model_dump(mode="json"), indent=2, ensure_ascii=False).encode(
                "utf-8"
            ),
            created_paths=created_paths,
        )
        exported.append(
            ExportedFileInfo(
                relative_path=schema_meta.relative_path,
                format="json",
                split="metadata",
                record_count=len(records),
                file_size=schema_meta.size_bytes,
                sha256_checksum=schema_meta.sha256,
                verified=True,
            )
        )

        # 4. Provenance JSON
        prov_meta, _ = save_immutable_bytes(
            storage=storage,
            project_slug=project_slug,
            relative_path=f"{base_dir}/provenance.json",
            data=json.dumps(
                {
                    "dataset_name": dataset_name,
                    "dataset_version": dataset_version,
                    "commercial_ready": False,
                    "license_verified": False,
                    "provenance_summary": provenance_summary,
                },
                indent=2,
                ensure_ascii=False,
            ).encode("utf-8"),
            created_paths=created_paths,
        )
        exported.append(
            ExportedFileInfo(
                relative_path=prov_meta.relative_path,
                format="json",
                split="metadata",
                record_count=len(records),
                file_size=prov_meta.size_bytes,
                sha256_checksum=prov_meta.sha256,
                verified=True,
            )
        )

        # 5. Hugging Face dataset_info.json
        split_info = (
            {
                k: {"num_examples": len(v)}
                for k, v in sorted(splits.items())
                if k != "full"
            }
            if splits and any(k != "full" for k in splits)
            else {"train": {"num_examples": len(records)}}
        )
        info_payload = {
            "dataset_name": dataset_name,
            "version": f"{dataset_version}.0.0",
            "features": {f.name: {"dtype": f.field_type} for f in schema.fields},
            "splits": split_info,
            "commercial_ready": False,
        }
        info_meta, _ = save_immutable_bytes(
            storage=storage,
            project_slug=project_slug,
            relative_path=f"{base_dir}/dataset_info.json",
            data=json.dumps(info_payload, indent=2, ensure_ascii=False).encode("utf-8"),
            created_paths=created_paths,
        )
        exported.append(
            ExportedFileInfo(
                relative_path=info_meta.relative_path,
                format="json",
                split="metadata",
                record_count=len(records),
                file_size=info_meta.size_bytes,
                sha256_checksum=info_meta.sha256,
                verified=True,
            )
        )
        return exported

