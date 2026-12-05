"""Phase 10 Step 1 tests: multi-batch target_size, taxonomy, CSV export, script diagnostics."""

import asyncio
import csv
import hashlib
import io
import json
import uuid
from pathlib import Path
from typing import Any

from app.agents import AgentExecutionContext, AgentExecutionStatus
from app.agents.validator.agent import ValidatorAgent, ValidatorInput
from app.core.config import Settings
from app.database.models.dataset_spec import DatasetSpecification
from app.exporting import (
    CsvExporter,
    DatasetCardGenerator,
    ExportFormat,
    ExportService,
)
from app.intelligence import DatasetIntelligenceService, TextIntelligenceAnalyzer
from app.llm import LLMProvider, LLMProviderName, LLMResponse, ModelRouter
from app.registries import PromptRegistry, SchemaRegistry, TemplateRegistry
from app.storage import LocalStorage, StorageService, workflow_artifact_prefix
from app.validators import SchemaValidator
from app.workflows import WorkflowGraphState, build_dataset_workflow_graph


class _SequenceStubProvider(LLMProvider):
    """Deterministic stub provider returning queued structured JSON responses."""

    provider_name = LLMProviderName.OLLAMA

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self._responses = list(responses)
        self.synth_calls: list[int] = []

    async def generate(self, request: Any) -> LLMResponse:
        raise NotImplementedError

    async def generate_structured(self, request: Any) -> LLMResponse:
        payload = self._responses.pop(0) if self._responses else {}
        if "records" in payload:
            self.synth_calls.append(len(payload["records"]))
        return LLMResponse(
            provider=LLMProviderName.OLLAMA,
            model="test-local-model",
            content=json.dumps(payload),
            parsed_json=payload,
            duration_ms=1.0,
        )

    async def health_check(self) -> dict[str, Any]:
        return {"available": True}

    async def get_available_models(self) -> list[Any]:
        return []


def _make_ctx(
    tmp_path: Path, provider: LLMProvider
) -> tuple[AgentExecutionContext, StorageService]:
    base = Settings()
    settings = Settings(
        adb_workspace_root=base.adb_workspace_root,
        projects_dir=str(tmp_path / "projects"),
        default_local_model="test-local-model",
    )
    storage = StorageService(LocalStorage(settings.resolved_projects_dir))
    storage.create_project_workspace("p10-proj")
    schema_reg = SchemaRegistry(settings.resolved_schemas_dir)
    ctx = AgentExecutionContext(
        model_router=ModelRouter(settings=settings, providers={LLMProviderName.OLLAMA: provider}),
        prompt_registry=PromptRegistry(settings.resolved_prompts_dir),
        schema_registry=schema_reg,
        template_registry=TemplateRegistry(settings.resolved_templates_dir, schema_reg),
        storage_service=storage,
    )
    return ctx, storage


def _qa_record(idx: int, cat: str = "billing") -> dict[str, Any]:
    return {
        "record_id": f"rec-{idx}",
        "question": f"Unique support question number {idx} about {cat}?",
        "answer": f"Detailed support answer number {idx}.",
        "category": cat,
        "origin": "synthetic",
    }


def _base_workflow_state(*, target_size: int, batch_size: int) -> WorkflowGraphState:
    return {
        "workflow_run_id": str(uuid.uuid4()),
        "project_id": str(uuid.uuid4()),
        "project_slug": "p10-proj",
        "project_name": "P10Proj",
        "specification_id": str(uuid.uuid4()),
        "dataset_name": "P10 Support QA",
        "dataset_type": "qa",
        "description": "Phase 10 multi-batch and taxonomy validation test dataset.",
        "target_size": target_size,
        "schema_id": "qa-pairs",
        "schema_version": "v1",
        "batch_size": batch_size,
        "enable_targeted_regeneration": False,
        "spec_schema_definition": {"schema_id": "qa-pairs", "schema_version": "v1"},
        "spec_taxonomy": {"classes": ["billing", "cancellation"], "label_field": "category"},
        "spec_language_requirements": {"primary_language": "en"},
        "status": "running",
        "revision_count": 0,
        "max_revisions": 1,
        "max_retries": 0,
        "cancellation_requested": False,
        "warnings": [],
        "errors": [],
        "transitions": [],
    }


def test_b2_multibatch_target_size_accounting_and_recovery(tmp_path: Path) -> None:
    """B2: target_size=12 with batch_size=5 accumulates across >=3 batches, ignores bad/dups."""
    # Batch 0: 5 records (1 invalid label, 1 duplicate of rec-1, 3 valid unique) -> +3 (total 3)
    # Batch 1: 5 records (5 valid unique) -> +5 (total 8)
    # Batch 2: 4 records (4 valid unique) -> +4 (total 12)
    batch0 = [
        _qa_record(1, "billing"),
        _qa_record(1, "billing"),  # exact duplicate
        _qa_record(2, "unknown_cat"),  # invalid taxonomy label
        _qa_record(3, "cancellation"),
        _qa_record(4, "billing"),
    ]
    batch1 = [_qa_record(i, "billing" if i % 2 == 0 else "cancellation") for i in range(5, 10)]
    batch2 = [_qa_record(i, "billing" if i % 2 == 0 else "cancellation") for i in range(10, 14)]

    stub = _SequenceStubProvider(
        responses=[
            {
                "dataset_goal": "Support QA",
                "recommended_schema_id": "qa-pairs",
                "recommended_schema_version": "v1",
                "task_list": ["research", "synthesize"],
                "clarification_needed": False,
                "clarification_questions": [],
            },
            {"domain_summary": "QA", "recommended_sources": [], "key_concepts": []},
            {"records": batch0},
            {"records": batch1},
            {"records": batch2},
            {"review_status": "passed", "summary": "OK", "findings": [], "recommendations": []},
        ]
    )
    ctx, _ = _make_ctx(tmp_path / "b12", provider=stub)
    graph = build_dataset_workflow_graph(context=ctx)
    out = asyncio.run(
        graph.ainvoke(_base_workflow_state(target_size=12, batch_size=5))  # type: ignore[arg-type]
    )
    assert out["status"] in ("completed", "completed_with_warnings")
    assert len(stub.synth_calls) == 3
    assert len(out["curated_records"]) == 12
    assert len({r["record_id"] for r in out["curated_records"]}) == 12

    # Target size below batch_size (target=3, batch_size=5) -> 1 batch of 3
    stub_small = _SequenceStubProvider(
        responses=[
            {
                "dataset_goal": "Support QA",
                "recommended_schema_id": "qa-pairs",
                "recommended_schema_version": "v1",
                "task_list": ["research", "synthesize"],
                "clarification_needed": False,
                "clarification_questions": [],
            },
            {"domain_summary": "QA", "recommended_sources": [], "key_concepts": []},
            {
                "records": [
                    _qa_record(i, "billing" if i % 2 == 0 else "cancellation") for i in range(1, 4)
                ]
            },
            {"review_status": "passed", "summary": "OK", "findings": [], "recommendations": []},
        ]
    )
    ctx_s, _ = _make_ctx(tmp_path / "b3", provider=stub_small)
    out_s = asyncio.run(
        build_dataset_workflow_graph(context=ctx_s).ainvoke(
            _base_workflow_state(target_size=3, batch_size=5)  # type: ignore[arg-type]
        )
    )
    assert len(stub_small.synth_calls) == 1
    assert len(out_s["curated_records"]) == 3

    # Target size above 50 (target=55, batch_size=50) -> 2 batches
    b50 = [_qa_record(i, "billing" if i % 2 == 0 else "cancellation") for i in range(1, 51)]
    b5 = [_qa_record(i, "billing" if i % 2 == 0 else "cancellation") for i in range(51, 56)]
    stub_big = _SequenceStubProvider(
        responses=[
            {
                "dataset_goal": "Support QA",
                "recommended_schema_id": "qa-pairs",
                "recommended_schema_version": "v1",
                "task_list": ["research", "synthesize"],
                "clarification_needed": False,
                "clarification_questions": [],
            },
            {"domain_summary": "QA", "recommended_sources": [], "key_concepts": []},
            {"records": b50},
            {"records": b5},
            {"review_status": "passed", "summary": "OK", "findings": [], "recommendations": []},
        ]
    )
    ctx_b, _ = _make_ctx(tmp_path / "b55", provider=stub_big)
    out_b = asyncio.run(
        build_dataset_workflow_graph(context=ctx_b).ainvoke(
            _base_workflow_state(target_size=55, batch_size=50)  # type: ignore[arg-type]
        )
    )
    assert len(stub_big.synth_calls) == 2
    assert len(out_b["curated_records"]) == 55

    # Recovery idempotency: pre-persisted batch 0 is reused without calling synthesizer again
    stub_rec = _SequenceStubProvider(
        responses=[
            {"records": [_qa_record(3, "billing"), _qa_record(4, "cancellation")]},
        ]
    )
    ctx_r, storage_r = _make_ctx(tmp_path / "rec", provider=stub_rec)
    state_r = _base_workflow_state(target_size=4, batch_size=2)
    prefix_r = workflow_artifact_prefix(state_r["workflow_run_id"])
    storage_r.save_file(
        "p10-proj",
        f"{prefix_r}03_generation/batches/batch-rev-0-b0.json",
        json.dumps([_qa_record(1, "billing"), _qa_record(2, "cancellation")]),
        overwrite=True,
    )
    graph_r = build_dataset_workflow_graph(context=ctx_r)
    synth_out = asyncio.run(
        graph_r.nodes["synthesizer"].ainvoke(state_r)  # type: ignore[arg-type]
    )
    assert (
        len(stub_rec.synth_calls) == 1
    )  # only batch 1 called LLM; batch 0 reconciled from storage
    assert len(synth_out["candidate_records"]) == 4

    # Shortfall reporting when progress stops early
    stub_short = _SequenceStubProvider(
        responses=[
            {"records": [_qa_record(1, "billing")]},
            {"records": [_qa_record(1, "billing")]},  # duplicate -> 0 progress
            {"records": [_qa_record(1, "billing")]},
            {"records": [_qa_record(1, "billing")]},
        ]
    )
    ctx_sh, _ = _make_ctx(tmp_path / "short", provider=stub_short)
    graph_sh = build_dataset_workflow_graph(context=ctx_sh)
    short_out = asyncio.run(
        graph_sh.nodes["synthesizer"].ainvoke(
            _base_workflow_state(target_size=5, batch_size=2)  # type: ignore[arg-type]
        )
    )
    assert len(short_out["candidate_records"]) == 1
    assert any("shortfall" in w.lower() for w in short_out["warnings"])


def test_b3_taxonomy_label_enforcement_end_to_end(tmp_path: Path) -> None:
    """B3: ValidatorAgent rejects unknown/missing taxonomy labels & passes valid or untaxonomied."""
    ctx, _ = _make_ctx(tmp_path, provider=_SequenceStubProvider([]))
    agent = ValidatorAgent()
    taxonomy = {"classes": ["check_balance", "block_card"], "label_field": "label"}

    # Valid labels pass
    res_ok = asyncio.run(
        agent.execute(
            ValidatorInput(
                schema_id="classification",
                records=[
                    {
                        "record_id": "1",
                        "text": "Check my account balance",
                        "label": "check_balance",
                        "origin": "synthetic",
                    },
                    {
                        "record_id": "2",
                        "text": "Please block my card",
                        "label": "block_card",
                        "origin": "synthetic",
                    },
                ],
                taxonomy=taxonomy,
            ),
            ctx,
        )
    )
    assert res_ok.status == AgentExecutionStatus.SUCCESS
    assert res_ok.output is not None and res_ok.output.passed is True

    # Unknown label fails
    res_bad = asyncio.run(
        agent.execute(
            ValidatorInput(
                schema_id="classification",
                records=[
                    {
                        "record_id": "1",
                        "text": "Hello world",
                        "label": "invented_intent",
                        "origin": "synthetic",
                    },
                ],
                taxonomy=taxonomy,
            ),
            ctx,
        )
    )
    assert res_bad.status == AgentExecutionStatus.BLOCKED
    assert res_bad.output is not None and res_bad.output.passed is False
    assert any(
        "taxonomy" in issue.message.lower() for f in res_bad.output.findings for issue in f.issues
    )

    # Missing label fails
    schema = ctx.schema_registry.load_schema("classification", version="v1")  # type: ignore[union-attr]
    findings_miss, invalid_miss = SchemaValidator().validate(
        schema,
        [{"record_id": "1", "text": "Hello world", "label": "", "origin": "synthetic"}],
        taxonomy=taxonomy,
    )
    assert 0 in invalid_miss
    assert any(f.rule_id == "SCHEMA_TAXONOMY_LABEL" for f in findings_miss)

    # Dataset without taxonomy retains normal behavior (instruction-tuning)
    res_notax = asyncio.run(
        agent.execute(
            ValidatorInput(
                schema_id="instruction-tuning",
                records=[
                    {
                        "record_id": "1",
                        "instruction": "Summarize this sentence.",
                        "input": None,
                        "response": "Short summary.",
                        "origin": "synthetic",
                    }
                ],
                taxonomy=None,
            ),
            ctx,
        )
    )
    assert res_notax.status in (
        AgentExecutionStatus.SUCCESS,
        AgentExecutionStatus.PASSED_WITH_WARNINGS,
    )
    assert res_notax.output is not None and res_notax.output.passed is True


def test_b4_csv_export_unicode_splits_and_formula_safety(tmp_path: Path) -> None:
    """B4: CSV export preserves Unicode, special chars, splits, checksums, & formula safety."""
    storage = StorageService(LocalStorage(tmp_path / "projects"))
    storage.create_project_workspace("csv-proj")
    schema = SchemaRegistry(Settings().resolved_schemas_dir).load_schema("classification", "v1")

    records = [
        {
            "record_id": "r1",
            "text": 'ನಮಸ್ಕಾರ, ನನ್ನ "balance" ಚೆಕ್ ಮಾಡಿ\nPlease check',
            "label": "check_balance",
            "origin": "synthetic",
        },
        {
            "record_id": "r2",
            "text": "=CMD('calc')",
            "label": "block_card",
            "origin": "synthetic",
        },
        {
            "record_id": "r3",
            "text": None,  # handled as empty field
            "label": "check_balance",
            "origin": "synthetic",
        },
    ]
    splits = {"train": records[:2], "val": records[2:], "test": []}

    # Raw roundtrip check (protect_formula_injection=False)
    info = CsvExporter().export_records(
        storage=storage,
        project_slug="csv-proj",
        records=records[:1],
        schema=schema,
        relative_path="07_packaging/raw_check.csv",
        protect_formula_injection=False,
    )
    raw_bytes = storage.read_file("csv-proj", info.relative_path)
    assert info.sha256_checksum == hashlib.sha256(raw_bytes).hexdigest()
    parsed = list(csv.DictReader(io.StringIO(raw_bytes.decode("utf-8"))))
    assert list(parsed[0].keys()) == ["record_id", "text", "label", "origin"]
    assert parsed[0]["text"] == records[0]["text"]

    # Full ExportService across all 4 formats including CSV + splits
    res = ExportService().export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="csv-proj",
        workflow_id="wf-csv-1",
        dataset_name="KannadaCSV",
        dataset_type="classification",
        schema=schema,
        records=records,
        formats=[
            ExportFormat.JSONL,
            ExportFormat.PARQUET,
            ExportFormat.CSV,
            ExportFormat.HUGGINGFACE,
        ],
        splits=splits,
        validation_summary={"passed": True},
        benchmark_summary={"record_count": 3},
        split_summary={"train": 2, "val": 1, "test": 0},
        include_review_package=False,
    )
    assert "csv" in res.manifest.export_formats
    csv_files = [f for f in res.files if f.format == "csv"]
    assert {f.split for f in csv_files} == {"full", "train", "val", "test"}
    for f in csv_files:
        data = storage.read_file("csv-proj", f.relative_path)
        assert hashlib.sha256(data).hexdigest() == f.sha256_checksum
    full_csv = storage.read_file(
        "csv-proj", next(f.relative_path for f in csv_files if f.split == "full")
    )
    rows = list(csv.DictReader(io.StringIO(full_csv.decode("utf-8"))))
    assert rows[1]["text"] == "'=CMD('calc')"  # formula injection neutralized in CSV
    assert records[1]["text"] == "=CMD('calc')"  # underlying record not mutated
    assert rows[2]["text"] == ""


def test_b5_kannada_english_script_diagnostics_and_dataset_card(tmp_path: Path) -> None:
    """B5: Script diagnostics measure U+0C80-U+0CFF & Latin accurately without false claims."""
    spec = DatasetSpecification(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        version=1,
        dataset_name="KnEnIntent",
        dataset_type="classification",
        description="Kannada-English chatbot intent classification dataset.",
        target_size=4,
        schema_definition={"schema_id": "classification", "schema_version": "v1"},
        taxonomy={"classes": ["check_balance", "greet"], "label_field": "label"},
        language_requirements={"primary_language": "kn", "languages": ["kn", "en"]},
    )
    records = [
        {"record_id": "1", "text": "ನಮಸ್ಕಾರ", "label": "greet", "origin": "synthetic"},
        {
            "record_id": "2",
            "text": "Check my balance",
            "label": "check_balance",
            "origin": "synthetic",
        },
        {
            "record_id": "3",
            "text": "ನನ್ನ balance ಎಷ್ಟು ಇದೆ?",
            "label": "check_balance",
            "origin": "synthetic",
        },
        {"record_id": "4", "text": "   !!!   ", "label": "greet", "origin": "synthetic"},
    ]
    summary, findings, _ = TextIntelligenceAnalyzer().analyze(records, spec=spec)
    sd = summary.script_diagnostics
    assert sd is not None
    assert sd.kannada_char_count > 0
    assert sd.latin_char_count > 0
    assert sd.records_with_kannada == 2  # r1, r3
    assert sd.records_with_latin == 2  # r2, r3
    assert sd.records_mixed_kannada_latin == 1  # r3
    assert sd.records_without_kannada_or_latin == 1  # r4 punctuation-only
    assert "unicode_kannada_block_U+0C80_U+0CFF" in sd.checks_performed
    assert "transliterated_kannada_detection" in sd.checks_not_performed
    assert "native_speaker_accuracy" in sd.checks_not_performed
    assert any(f.finding_id == "text_script_diagnostics" for f in findings)

    # Declared Kannada with 0 Kannada-script records emits honest warning
    _, latin_only_findings, _ = TextIntelligenceAnalyzer().analyze(
        [{"record_id": "1", "text": "Nanna balance check maadi", "label": "check_balance"}],
        spec=spec,
    )
    assert any(f.finding_id == "text_declared_kannada_script_absent" for f in latin_only_findings)

    # Dataset card accurately states limitations
    schema = SchemaRegistry(Settings().resolved_schemas_dir).load_schema("classification", "v1")
    card = DatasetCardGenerator().render(
        dataset_name="KnEnIntent",
        description="Kannada-English intent dataset",
        dataset_type="classification",
        dataset_version=1,
        schema=schema,
        records=records,
    )
    assert "transliterated-language validity" in card
    assert "native-speaker accuracy" in card
    assert "Human review is required" in card

    # DatasetIntelligenceService integration preserves script_diagnostics in report
    storage = StorageService(LocalStorage(tmp_path / "intel"))
    storage.create_project_workspace("p10-intel")
    rep = DatasetIntelligenceService(storage=storage).analyze_in_memory(
        spec=spec,
        records=records,
        project_slug="p10-intel",
        persist=False,
    )
    assert rep.text_summary is not None
    assert rep.text_summary.script_diagnostics is not None
    assert rep.text_summary.script_diagnostics.records_mixed_kannada_latin == 1


def test_b2_batch_cache_fail_closed_recovery_cases(tmp_path: Path) -> None:
    """B2: Corrupt/unreadable batch cache fails closed without LLM call or overwrite."""
    from unittest.mock import patch

    from app.storage import StoragePermissionError

    # Corrupt JSON, non-list JSON, and list with non-dict element
    for case_name, bad_payload in [
        ("corrupt_json", "{not-valid-json"),
        ("non_list", json.dumps({"unexpected": "object"})),
        ("non_dict_elem", json.dumps(["not-a-dict"])),
    ]:
        stub = _SequenceStubProvider(responses=[{"records": [_qa_record(1, "billing")]}])
        ctx, storage = _make_ctx(tmp_path / case_name, provider=stub)
        state = _base_workflow_state(target_size=2, batch_size=2)
        prefix = workflow_artifact_prefix(state["workflow_run_id"])
        batch_rel = f"{prefix}03_generation/batches/batch-rev-0-b0.json"
        storage.save_file("p10-proj", batch_rel, bad_payload, overwrite=True)

        graph = build_dataset_workflow_graph(context=ctx)
        out = asyncio.run(graph.nodes["synthesizer"].ainvoke(state))  # type: ignore[arg-type]
        assert out["status"] == "failed"
        assert len(stub.synth_calls) == 0
        assert any(batch_rel in err for err in out["errors"])
        assert storage.read_file("p10-proj", batch_rel).decode("utf-8") == bad_payload

    # Non-not-found storage read error (StoragePermissionError)
    stub_err = _SequenceStubProvider(responses=[{"records": [_qa_record(1, "billing")]}])
    ctx_err, storage_err = _make_ctx(tmp_path / "perm_err", provider=stub_err)
    state_err = _base_workflow_state(target_size=2, batch_size=2)
    prefix_err = workflow_artifact_prefix(state_err["workflow_run_id"])
    batch_rel_err = f"{prefix_err}03_generation/batches/batch-rev-0-b0.json"
    sentinel = '[{"record_id": "keep"}]'
    storage_err.save_file("p10-proj", batch_rel_err, sentinel, overwrite=True)
    orig_read = storage_err.read_file

    def _perm_fail(project_slug: str, relative_path: str) -> bytes:
        if relative_path == batch_rel_err:
            raise StoragePermissionError("permission denied")
        return orig_read(project_slug, relative_path)

    graph_err = build_dataset_workflow_graph(context=ctx_err)
    with patch.object(storage_err, "read_file", side_effect=_perm_fail):
        out_err = asyncio.run(
            graph_err.nodes["synthesizer"].ainvoke(state_err)  # type: ignore[arg-type]
        )
    assert out_err["status"] == "failed"
    assert len(stub_err.synth_calls) == 0
    assert any(batch_rel_err in err for err in out_err["errors"])
    assert orig_read("p10-proj", batch_rel_err).decode("utf-8") == sentinel


def test_b4_csv_value_level_roundtrip_and_corruption_detection(tmp_path: Path) -> None:
    """B4: Value-level CSV verification checks all cell types and fails on altered values."""
    from unittest.mock import patch

    import pytest

    from app.exporting.exceptions import ExportEngineError

    storage = StorageService(LocalStorage(tmp_path / "csv_val"))
    storage.create_project_workspace("csv-val")

    records: list[dict[str, Any]] = [
        {
            "id": 1,
            "score": 98.5,
            "active": True,
            "neg": "-5",
            "text": 'Hello, "ಕನ್ನಡ" + English\nLine 2',
            "nullable_field": None,
            "meta": {"lang": "kn-en", "tags": ["a", "b"]},
            "formula": "=SUM(A1:A2)",
        }
    ]
    orig_snapshot = json.loads(json.dumps(records))
    info = CsvExporter().export_records(
        storage=storage,
        project_slug="csv-val",
        records=records,
        relative_path="07_packaging/rich.csv",
        protect_formula_injection=True,
    )
    assert info.verified is True
    assert records == orig_snapshot  # underlying records never mutated

    # Deliberately altered CSV read-back (with matching FileMetadata hash) must fail value check
    tampered_csv = (
        b"active,formula,id,meta,neg,nullable_field,score,text\n"
        b'true,\'=SUM(A1:A2),1,"{""lang"": ""kn-en"", ""tags"": [""a"", ""b""]}"'
        b",-5,,98.5,TAMPERED\n"
    )
    tampered_sha = hashlib.sha256(tampered_csv).hexdigest()

    from app.storage.base import FileMetadata

    def _fake_save(**kwargs: Any) -> tuple[FileMetadata, bool]:
        from datetime import datetime, timezone

        return (
            FileMetadata(
                relative_path=kwargs["relative_path"],
                size_bytes=len(tampered_csv),
                sha256=tampered_sha,
                modified_at=datetime.now(timezone.utc),
            ),
            True,
        )

    with (
        patch("app.exporting.csv_exporter.save_immutable_bytes", side_effect=_fake_save),
        patch.object(storage, "read_file", return_value=tampered_csv),
        pytest.raises(ExportEngineError, match="CSV round-trip value mismatch"),
    ):
        CsvExporter().export_records(
            storage=storage,
            project_slug="csv-val",
            records=records,
            relative_path="07_packaging/tampered.csv",
            protect_formula_injection=True,
        )


def test_b3_workflow_level_taxonomy_propagation(tmp_path: Path) -> None:
    """B3: LangGraph workflow propagates spec_taxonomy to validator_node."""
    # Invalid taxonomy label reaches validator_node inside the compiled graph -> rejected
    ctx_bad, _ = _make_ctx(tmp_path / "wf_bad_tax", provider=_SequenceStubProvider([]))
    graph_bad = build_dataset_workflow_graph(context=ctx_bad)
    state_bad = _base_workflow_state(target_size=1, batch_size=1)
    state_bad["curated_records"] = [_qa_record(1, "unlisted_category")]
    state_bad["max_revisions"] = 0
    out_bad = asyncio.run(
        graph_bad.nodes["validator"].ainvoke(state_bad)  # type: ignore[arg-type]
    )
    assert out_bad["status"] == "waiting_for_input"
    assert out_bad["validation_result"]["passed"] is False
    assert any(
        "taxonomy" in issue["message"].lower()
        for f in out_bad["validation_result"]["findings"]
        for issue in f["issues"]
    )

    # Valid taxonomy label goes through actual full graph -> validator passes
    stub_good = _SequenceStubProvider(
        responses=[
            {
                "dataset_goal": "Support QA",
                "recommended_schema_id": "qa-pairs",
                "recommended_schema_version": "v1",
                "task_list": ["research", "synthesize"],
                "clarification_needed": False,
                "clarification_questions": [],
            },
            {"domain_summary": "QA", "recommended_sources": [], "key_concepts": []},
            {"records": [_qa_record(1, "billing")]},
            {"review_status": "passed", "summary": "OK", "findings": [], "recommendations": []},
        ]
    )
    ctx_good, _ = _make_ctx(tmp_path / "wf_good_tax", provider=stub_good)
    graph_good = build_dataset_workflow_graph(context=ctx_good)
    out_good = asyncio.run(
        graph_good.ainvoke(_base_workflow_state(target_size=1, batch_size=1))  # type: ignore[arg-type]
    )
    assert out_good["validation_result"]["passed"] is True
    assert out_good["validation_result"]["valid_count"] == 1
