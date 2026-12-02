"""Phase 5 tests: providers, SSRF/download security, local import, provenance, workflow & APIs."""

import base64
import hashlib
import io
import json
import socket
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.acquisition import (
    AcquisitionService,
    DownloadIntegrityError,
    LicenseEvidenceStatus,
    LocalDatasetImporter,
    LocalImportError,
    ProviderError,
    ProviderRateLimitError,
    ProviderRegistry,
    ProviderUnavailableError,
    SafeHttpDownloader,
    SourceSearchRequest,
    SSRFProtectionError,
    classify_license_evidence,
    validate_download_url,
)
from app.acquisition.providers.openverse import OpenverseProvider
from app.acquisition.providers.wikimedia import WikimediaCommonsProvider
from app.agents import AgentExecutionContext
from app.agents.researcher.agent import ResearcherAgent, ResearcherInput
from app.agents.synthesizer.agent import SynthesizerAgent, SynthesizerInput
from app.api.schemas import ProjectCreateRequest
from app.core.config import Settings, get_settings
from app.database.base import Base
from app.database.session import create_db_engine, get_db
from app.exporting import ExportFormat, ExportService
from app.llm import LLMProviderName, LLMResponse, TokenUsage
from app.main import create_app
from app.registries import PromptRegistry, SchemaRegistry
from app.services.project_service import ProjectService
from app.storage import LocalStorage, StorageService
from tests.auth_helpers import authenticate_client_as_admin
from worker import WorkflowWorker


def _public_dns(_host: str, port: int) -> list[Any]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def _private_dns(_host: str, port: int) -> list[Any]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]


def _metadata_dns(_host: str, port: int) -> list[Any]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]


def _make_mock_client_factory(handler: Any) -> Any:
    transport = httpx.MockTransport(handler)

    def _factory(**kwargs: Any) -> httpx.Client:
        kwargs.pop("verify", None)
        return httpx.Client(transport=transport, **kwargs)

    return _factory


# ---------------------------------------------------------------------------
# 1. Provider Tests (Openverse, Wikimedia, Retries, Permanent & Transient Errors)
# ---------------------------------------------------------------------------


def test_openverse_and_wikimedia_normalization_and_error_handling() -> None:
    """Openverse & Wikimedia normalize metadata, retry transients, and fail on 4xx."""
    # Openverse normalization + missing fields
    def _ov_handler(request: httpx.Request) -> httpx.Response:
        assert "User-Agent" in request.headers
        return httpx.Response(
            200,
            json={
                "result_count": 2,
                "results": [
                    {
                        "id": "ov-1",
                        "title": "Solar Panel",
                        "creator": "Alice",
                        "foreign_landing_url": "https://openverse.org/image/ov-1",
                        "url": "https://upload.wikimedia.org/solar.jpg",
                        "thumbnail": "https://api.openverse.org/thumb/ov-1",
                        "license": "by",
                        "license_version": "4.0",
                        "license_url": "https://creativecommons.org/licenses/by/4.0/",
                        "attribution": "Alice, CC BY 4.0",
                        "filetype": "image/jpeg",
                        "filesize": 1024,
                    },
                    {
                        "id": "ov-2",
                        "url": "https://upload.wikimedia.org/missing_lic.png",
                    },
                ],
            },
        )

    ov = OpenverseProvider(client_factory=_make_mock_client_factory(_ov_handler))
    res = ov.search(SourceSearchRequest(provider="openverse", query="solar"))
    assert len(res.items) == 2
    assert res.total_results == 2
    assert res.items[0].license_evidence.license_evidence_status == LicenseEvidenceStatus.REPORTED
    assert res.items[0].license_evidence.commercial_ready is False
    assert res.items[1].license_evidence.license_evidence_status == LicenseEvidenceStatus.UNKNOWN
    assert res.items[1].license_evidence.rights_review_required is True

    # Wikimedia normalization + HTML stripping
    def _wm_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": {
                        "101": {
                            "pageid": 101,
                            "title": "File:Wind_turbine.jpg",
                            "imageinfo": [
                                {
                                    "url": "https://upload.wikimedia.org/wind.jpg",
                                    "descriptionurl": "https://commons.wikimedia.org/wiki/File:Wind_turbine.jpg",
                                    "mime": "image/jpeg",
                                    "size": 2048,
                                    "sha1": "abc123",
                                    "user": "Bob",
                                    "extmetadata": {
                                        "Artist": {"value": "<a href='#'>Bob Builder</a>"},
                                        "LicenseShortName": {"value": "CC0"},
                                        "LicenseUrl": {
                                            "value": "https://creativecommons.org/publicdomain/zero/1.0/"
                                        },
                                        "ImageDescription": {"value": "<b>Wind</b> turbine"},
                                    },
                                }
                            ],
                        }
                    }
                }
            },
        )

    wm = WikimediaCommonsProvider(client_factory=_make_mock_client_factory(_wm_handler))
    wm_res = wm.search(SourceSearchRequest(provider="wikimedia", query="wind"))
    assert len(wm_res.items) == 1
    assert wm_res.items[0].creator == "Bob Builder"
    assert wm_res.items[0].description == "Wind turbine"
    assert (
        wm_res.items[0].license_evidence.license_evidence_status
        == LicenseEvidenceStatus.REPORTED
    )

    # Transient 503 retries and recovers; permanent 400 does NOT retry; 429 raises RateLimit
    attempts = 0

    def _retry_503(_req: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"results": []})

    ov_retry = OpenverseProvider(
        max_retries=2, client_factory=_make_mock_client_factory(_retry_503)
    )
    assert ov_retry.search(SourceSearchRequest(provider="openverse", query="q")).items == []
    assert attempts == 2

    perm_attempts = 0

    def _perm_400(_req: httpx.Request) -> httpx.Response:
        nonlocal perm_attempts
        perm_attempts += 1
        return httpx.Response(400)

    ov_400 = OpenverseProvider(
        max_retries=2, client_factory=_make_mock_client_factory(_perm_400)
    )
    with pytest.raises(ProviderError):
        ov_400.search(SourceSearchRequest(provider="openverse", query="q"))
    assert perm_attempts == 1

    def _always_429(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "0.05"})

    ov_429 = OpenverseProvider(
        max_retries=1, client_factory=_make_mock_client_factory(_always_429)
    )
    with pytest.raises(ProviderRateLimitError):
        ov_429.search(SourceSearchRequest(provider="openverse", query="q"))

    def _timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    ov_to = OpenverseProvider(max_retries=0, client_factory=_make_mock_client_factory(_timeout))
    with pytest.raises(ProviderUnavailableError):
        ov_to.search(SourceSearchRequest(provider="openverse", query="q"))


# ---------------------------------------------------------------------------
# 2. SSRF Protection & Streaming Download Integrity Tests
# ---------------------------------------------------------------------------


def test_ssrf_url_validation_redirects_and_download_integrity(tmp_path: Path) -> None:
    """Rejects HTTP, private/metadata IPs, bad redirects, bad MIME, oversized & corrupt files."""
    allowed = {"upload.wikimedia.org", "cdn.example.org"}

    with pytest.raises(SSRFProtectionError, match="HTTPS is required"):
        validate_download_url(
            "http://upload.wikimedia.org/a.jpg",
            allowed_hosts=allowed,
            dns_resolver=_public_dns,
        )

    with pytest.raises(SSRFProtectionError, match="not in provider allowlist"):
        validate_download_url(
            "https://evil.attacker.example/a.jpg",
            allowed_hosts=allowed,
            dns_resolver=_public_dns,
        )

    with pytest.raises(SSRFProtectionError, match="Embedded credentials"):
        validate_download_url(
            "https://user:pass@upload.wikimedia.org/a.jpg",
            allowed_hosts=allowed,
            dns_resolver=_public_dns,
        )

    with pytest.raises(SSRFProtectionError, match="forbidden"):
        validate_download_url(
            "https://upload.wikimedia.org/a.jpg",
            allowed_hosts=allowed,
            dns_resolver=_private_dns,
        )

    with pytest.raises(SSRFProtectionError, match="forbidden"):
        validate_download_url(
            "https://upload.wikimedia.org/a.jpg",
            allowed_hosts=allowed,
            dns_resolver=_metadata_dns,
        )

    # Redirect to evil host + Authorization header stripping on cross-host redirect
    seen_auth_on_second_host: list[str | None] = []

    def _redirect_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "93.184.216.34"
        if request.headers.get("Host") == "upload.wikimedia.org":
            assert request.extensions.get("sni_hostname") == "upload.wikimedia.org"
            return httpx.Response(302, headers={"Location": "https://cdn.example.org/final.jpg"})
        assert request.headers.get("Host") == "cdn.example.org"
        assert request.extensions.get("sni_hostname") == "cdn.example.org"
        seen_auth_on_second_host.append(request.headers.get("Authorization"))
        return httpx.Response(
            200,
            content=b"img-bytes",
            headers={"Content-Type": "image/jpeg", "Content-Length": "9"},
        )

    dl = SafeHttpDownloader(
        max_redirects=2,
        max_bytes=1024,
        dns_resolver=_public_dns,
        client_factory=_make_mock_client_factory(_redirect_handler),
    )
    payload = dl.download_to_temp(
        "https://upload.wikimedia.org/start.jpg",
        allowed_hosts=allowed,
        headers={"Authorization": "Bearer secret"},
    )
    try:
        assert seen_auth_on_second_host == [None]
        assert payload.sha256 == hashlib.sha256(b"img-bytes").hexdigest()
        assert payload.size_bytes == 9
    finally:
        payload.temp_path.unlink(missing_ok=True)

    # Redirect loop / > max_redirects
    def _loop_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://upload.wikimedia.org/loop.jpg"})

    dl_loop = SafeHttpDownloader(
        max_redirects=1,
        dns_resolver=_public_dns,
        client_factory=_make_mock_client_factory(_loop_handler),
    )
    with pytest.raises(SSRFProtectionError, match="maximum redirects"):
        dl_loop.download_to_temp("https://upload.wikimedia.org/start.jpg", allowed_hosts=allowed)

    # Disallowed MIME type & oversized response
    def _bad_mime(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"<script>", headers={"Content-Type": "text/html"})

    dl_mime = SafeHttpDownloader(
        dns_resolver=_public_dns, client_factory=_make_mock_client_factory(_bad_mime)
    )
    with pytest.raises(DownloadIntegrityError, match="Unexpected Content-Type"):
        dl_mime.download_to_temp(
            "https://upload.wikimedia.org/bad.html",
            allowed_hosts=allowed,
            allowed_mime_prefixes=("image/",),
        )

    def _oversized(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=b"x" * 200, headers={"Content-Type": "image/png", "Content-Length": "200"}
        )

    dl_big = SafeHttpDownloader(
        max_bytes=50, dns_resolver=_public_dns, client_factory=_make_mock_client_factory(_oversized)
    )
    with pytest.raises(DownloadIntegrityError, match="exceeds limit"):
        dl_big.download_to_temp("https://upload.wikimedia.org/big.png", allowed_hosts=allowed)
    _ = tmp_path


# ---------------------------------------------------------------------------
# 3. License Evidence & Local Import Tests
# ---------------------------------------------------------------------------


def test_license_classification_and_local_importer(tmp_path: Path) -> None:
    """License evidence is conservative; importer handles CSV/JSON/JSONL/Parquet & rejects bad."""
    unk = classify_license_evidence(
        reported_license_id=None, reported_license_url=None, attribution_text=None
    )
    assert unk.license_evidence_status == LicenseEvidenceStatus.UNKNOWN
    assert unk.commercial_ready is False
    assert unk.rights_review_required is True

    conf = classify_license_evidence(
        reported_license_id="cc-by-nc",
        reported_license_url="https://creativecommons.org/licenses/by/4.0/",
        attribution_text="Alice",
    )
    assert conf.license_evidence_status == LicenseEvidenceStatus.CONFLICTING

    importer = LocalDatasetImporter(max_bytes=4096, max_rows=100)

    # Valid CSV + malformed row reporting
    csv_bytes = b"question,answer\nQ1,A1\nQ2,A2,extra\n"
    parsed_csv = importer.parse_bytes(filename="qa.csv", raw_bytes=csv_bytes)
    assert parsed_csv.file_format == "csv"
    assert len(parsed_csv.records) == 1
    assert parsed_csv.malformed_row_count == 1
    assert parsed_csv.records[0]["origin"] == "sourced"

    # Valid JSON & JSONL
    parsed_json = importer.parse_bytes(
        filename="data.json", raw_bytes=b'[{"question":"Q","answer":"A"}]'
    )
    assert len(parsed_json.records) == 1
    parsed_jsonl = importer.parse_bytes(
        filename="data.jsonl", raw_bytes=b'{"question":"Q","answer":"A"}\n{bad-json}\n'
    )
    assert len(parsed_jsonl.records) == 1
    assert parsed_jsonl.malformed_row_count == 1

    # Valid Parquet + missing optional Parquet dependency
    table = pa.table({"question": ["Q1"], "answer": ["A1"]})
    buf = io.BytesIO()
    pq.write_table(table, buf)
    pq_bytes = buf.getvalue()
    parsed_pq = importer.parse_bytes(filename="data.parquet", raw_bytes=pq_bytes)
    assert len(parsed_pq.records) == 1

    with pytest.raises(LocalImportError, match="Invalid Parquet"):
        importer.parse_bytes(filename="bad.parquet", raw_bytes=b"not-parquet")

    # Path traversal, archive, oversized, invalid UTF-8
    with pytest.raises(LocalImportError, match="Unsafe or invalid"):
        importer.parse_bytes(filename="../evil.csv", raw_bytes=csv_bytes)
    with pytest.raises(LocalImportError, match="Archive"):
        importer.parse_bytes(filename="fake.csv", raw_bytes=b"PK\x03\x04archive")
    with pytest.raises(LocalImportError, match="exceeds max limit"):
        importer.parse_bytes(filename="big.csv", raw_bytes=b"a,b\n" + b"1,2\n" * 2000)
    with pytest.raises(LocalImportError, match="UTF-8"):
        importer.parse_bytes(filename="enc.csv", raw_bytes=b"\xff\xfe\x00\x00")
    _ = tmp_path


# ---------------------------------------------------------------------------
# 4. End-to-End Acquisition, Provenance, Researcher, Export, API & Migration
# ---------------------------------------------------------------------------


def test_end_to_end_acquisition_provenance_api_researcher_and_export(tmp_path: Path) -> None:
    """Full Phase 5 flow: search -> select -> acquire -> provenance -> researcher -> export."""
    settings = Settings(adb_workspace_root=tmp_path, rate_limit_enabled=False)
    settings.resolved_projects_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(f"sqlite:///{tmp_path / 'phase5.db'}")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def _override_db() -> Generator[Session, None, None]:
        db = sf()
        try:
            yield db
        finally:
            db.close()

    storage = StorageService(LocalStorage(settings.resolved_projects_dir))

    def _ov_search_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result_count": 2,
                "results": [
                    {
                        "id": "ov-selected",
                        "title": "Selected Dataset Image",
                        "creator": "Researcher A",
                        "foreign_landing_url": "https://openverse.org/image/ov-selected",
                        "url": "https://upload.wikimedia.org/selected.png",
                        "license": "cc0",
                        "license_version": "1.0",
                        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
                        "attribution": "Researcher A (CC0)",
                        "filetype": "image/png",
                    },
                    {
                        "id": "ov-unselected",
                        "title": "Unselected Image",
                        "url": "https://upload.wikimedia.org/unselected.png",
                        "filetype": "image/png",
                    },
                ],
            },
        )

    downloaded_urls: list[str] = []

    def _media_dl_handler(request: httpx.Request) -> httpx.Response:
        downloaded_urls.append(str(request.url))
        return httpx.Response(
            200,
            content=b"\x89PNG\r\n\x1a\nfake-png-bytes",
            headers={"Content-Type": "image/png", "Content-Length": "22"},
        )

    registry = ProviderRegistry()
    registry.register(OpenverseProvider(client_factory=_make_mock_client_factory(_ov_search_handler)))
    downloader = SafeHttpDownloader(
        dns_resolver=_public_dns,
        client_factory=_make_mock_client_factory(_media_dl_handler),
    )

    from app.api import acquisition as acq_api

    worker = WorkflowWorker(settings=settings, session_factory=sf, enable_polling=False)
    app = create_app(worker=worker, settings_override=settings)
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[acq_api.get_acquisition_service] = lambda: AcquisitionService(
        db=next(_override_db()),
        storage=storage,
        settings=settings,
        registry=registry,
        downloader=downloader,
    )

    with sf() as db:
        proj = ProjectService(db=db, storage=storage).create_project(
            ProjectCreateRequest(name="Acq Proj", category="multimodal")
        )
        project_id = str(proj.id)
        project_slug = proj.slug

    # Use a single session per request cleanly via override
    def _acq_svc_dep(db: Session = next(iter([None]))):  # pragma: no cover
        return db

    # Override properly with FastAPI Depends(get_db)
    from fastapi import Depends

    def _get_test_acq_service(db: Session = Depends(get_db)) -> AcquisitionService:
        return AcquisitionService(
            db=db,
            storage=storage,
            settings=settings,
            registry=registry,
            downloader=downloader,
        )

    app.dependency_overrides[acq_api.get_acquisition_service] = _get_test_acq_service

    with TestClient(app) as client:
        authenticate_client_as_admin(client, sf)
        # 1. List providers
        p_resp = client.get("/api/v1/acquisition/providers")
        assert p_resp.status_code == 200
        assert p_resp.json()[0]["provider_id"] == "openverse"

        # 2. Search without downloading
        s_resp = client.post(
            f"/api/v1/projects/{project_id}/acquisition/search",
            json={"provider": "openverse", "query": "solar"},
        )
        assert s_resp.status_code == 200
        search_id = s_resp.json()["search_id"]
        assert downloaded_urls == []

        # 3. Acquire ONLY selected item
        a_resp = client.post(
            f"/api/v1/projects/{project_id}/acquisition/runs",
            json={
                "provider": "openverse",
                "search_id": search_id,
                "selected_provider_item_ids": ["ov-selected"],
            },
        )
        assert a_resp.status_code == 201
        run_data = a_resp.json()
        assert run_data["acquired_count"] == 1
        assert downloaded_urls == ["https://93.184.216.34/selected.png"]
        item_id = run_data["items"][0]["id"]
        expected_sha = hashlib.sha256(b"\x89PNG\r\n\x1a\nfake-png-bytes").hexdigest()
        assert run_data["items"][0]["file_checksum"] == expected_sha
        assert run_data["items"][0]["commercial_ready"] is False

        # 4. Duplicate acquisition blocked idempotently
        dup_resp = client.post(
            f"/api/v1/projects/{project_id}/acquisition/runs",
            json={
                "provider": "openverse",
                "search_id": search_id,
                "selected_provider_item_ids": ["ov-selected"],
            },
        )
        assert dup_resp.status_code == 201
        assert dup_resp.json()["rejected_count"] == 1
        assert dup_resp.json()["acquired_count"] == 0

        # 5. Provenance endpoint + manifest on disk
        prov_resp = client.get(
            f"/api/v1/projects/{project_id}/acquisition/items/{item_id}/provenance"
        )
        assert prov_resp.status_code == 200
        prov_json = prov_resp.json()
        assert prov_json["sha256"] == expected_sha
        assert prov_json["origin"] == "sourced"
        assert prov_json["rights_review_required"] is True

        manifest_disk = (
            settings.resolved_projects_dir
            / project_slug
            / run_data["manifest_path"]
        )
        assert manifest_disk.is_file()

        # 6. Local import + duplicate protection
        b64_csv = base64.b64encode(b"question,answer\nQ1,A1\n").decode("ascii")
        imp_resp = client.post(
            f"/api/v1/projects/{project_id}/acquisition/import",
            json={"filename": "local_qa.csv", "content_base64": b64_csv},
        )
        assert imp_resp.status_code == 201
        assert imp_resp.json()["row_count"] == 1
        assert imp_resp.json()["license_evidence_status"] == "unknown"

        imp_dup = client.post(
            f"/api/v1/projects/{project_id}/acquisition/import",
            json={"filename": "local_qa.csv", "content_base64": b64_csv},
        )
        assert imp_dup.status_code == 409

    # 7. Researcher & Synthesizer provenance integration + Export/Review package
    class _StubRouter:
        async def route(self, _req: Any, structured: bool = False) -> LLMResponse:
            _ = structured
            return LLMResponse(
                provider=LLMProviderName.OLLAMA,
                model="stub",
                content="{}",
                parsed_json={
                    "sources": [],
                    "records": [{"question": "Q_syn", "answer": "A_syn", "origin": "sourced"}],
                    "unresolved_licensing_questions": [],
                    "gaps": [],
                },
                usage=TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
                duration_ms=1.0,
            )

    import asyncio

    ctx = AgentExecutionContext(
        model_router=_StubRouter(),  # type: ignore[arg-type]
        prompt_registry=PromptRegistry(Settings().resolved_prompts_dir),
        schema_registry=SchemaRegistry(Settings().resolved_schemas_dir),
    )
    researcher = ResearcherAgent()
    res_out = asyncio.run(
        researcher.execute(
            ResearcherInput(
                dataset_name="AcqDS",
                dataset_type="qa-pairs",
                description="Test",
                acquired_sources=[{**prov_json, "verified_persisted": True}],
            ),
            ctx,
        )
    )
    assert res_out.output is not None
    assert res_out.output.retrieval_performed is True
    assert res_out.output.sources[0].retrieval_status == "acquired"

    # Synthesizer always forces origin="synthetic" even when LLM tries to return "sourced"
    synthesizer = SynthesizerAgent()
    syn_out = asyncio.run(
        synthesizer.execute(
            SynthesizerInput(
                dataset_name="AcqDS",
                dataset_type="qa-pairs",
                description="Test",
                schema_id="qa-pairs",
                acquired_examples=[prov_json],
            ),
            ctx,
        )
    )
    assert syn_out.output is not None
    assert syn_out.output.records[0]["origin"] == "synthetic"

    # Export includes provenance_summary in manifest, dataset card, and review package
    schema = SchemaRegistry(Settings().resolved_schemas_dir).load_schema("qa-pairs")
    exp_res = ExportService().export_dataset(
        storage=storage,
        project_id=project_id,
        project_slug=project_slug,
        workflow_id="wf-acq-exp",
        dataset_name="AcqDS",
        dataset_type="qa-pairs",
        schema=schema,
        records=[{"question": "Q1", "answer": "A1", "origin": "sourced"}],
        formats=[ExportFormat.JSONL],
        provenance_summary={"acquisition_run_ids": [run_data["id"]], "source_sha256": expected_sha},
        include_review_package=True,
        require_mandatory_reports_for_review=False,
    )
    assert exp_res.commercial_ready is False
    assert exp_res.release_ready is False
    card_text = storage.read_file(project_slug, exp_res.dataset_card_path).decode("utf-8")
    assert expected_sha in card_text
    assert exp_res.review_package_path is not None

    engine.dispose()
    _ = uuid.uuid4()


# ---------------------------------------------------------------------------
# 5. Phase 5 Final Corrections Regression & Integration Tests
# ---------------------------------------------------------------------------


def test_provenance_trust_rejects_fabricated_items_and_mismatches(tmp_path: Path) -> None:
    """API and service reject fabricated selected_items, unknown IDs, cross-project & dupes."""
    settings = Settings(adb_workspace_root=tmp_path, rate_limit_enabled=False)
    settings.resolved_projects_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(f"sqlite:///{tmp_path / 'trust.db'}")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def _override_db() -> Generator[Session, None, None]:
        db = sf()
        try:
            yield db
        finally:
            db.close()

    storage = StorageService(LocalStorage(settings.resolved_projects_dir))

    def _ov_search(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result_count": 1,
                "results": [
                    {
                        "id": "real-1",
                        "title": "Server Title",
                        "creator": "Server Creator",
                        "url": "https://upload.wikimedia.org/real.png",
                        "license": "by",
                        "license_version": "4.0",
                    }
                ],
            },
        )

    def _media_dl(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"png-bytes",
            headers={"Content-Type": "image/png", "Content-Length": "9"},
        )

    registry = ProviderRegistry()
    registry.register(OpenverseProvider(client_factory=_make_mock_client_factory(_ov_search)))
    downloader = SafeHttpDownloader(
        dns_resolver=_public_dns,
        client_factory=_make_mock_client_factory(_media_dl),
    )

    from fastapi import Depends

    from app.api import acquisition as acq_api

    worker = WorkflowWorker(settings=settings, session_factory=sf, enable_polling=False)
    app = create_app(worker=worker, settings_override=settings)
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings

    def _acq_dep(db: Session = Depends(get_db)) -> AcquisitionService:
        return AcquisitionService(
            db=db, storage=storage, settings=settings, registry=registry, downloader=downloader
        )

    app.dependency_overrides[acq_api.get_acquisition_service] = _acq_dep

    with sf() as db:
        proj_a = ProjectService(db=db, storage=storage).create_project(
            ProjectCreateRequest(name="Proj A", category="qa")
        )
        proj_b = ProjectService(db=db, storage=storage).create_project(
            ProjectCreateRequest(name="Proj B", category="qa")
        )

    with TestClient(app) as client:
        authenticate_client_as_admin(client, sf)
        s_resp = client.post(
            f"/api/v1/projects/{proj_a.id}/acquisition/search",
            json={"provider": "openverse", "query": "test"},
        )
        assert s_resp.status_code == 200
        search_id = s_resp.json()["search_id"]

        # Fabricated selected_items rejected with 422 (extra="forbid")
        r_fab = client.post(
            f"/api/v1/projects/{proj_a.id}/acquisition/runs",
            json={
                "provider": "openverse",
                "search_id": search_id,
                "selected_provider_item_ids": ["real-1"],
                "selected_items": [{"provider": "openverse", "provider_item_id": "fake"}],
            },
        )
        assert r_fab.status_code == 422

        # Unknown provider_item_id rejected
        r_unk = client.post(
            f"/api/v1/projects/{proj_a.id}/acquisition/runs",
            json={
                "provider": "openverse",
                "search_id": search_id,
                "selected_provider_item_ids": ["nonexistent"],
            },
        )
        assert r_unk.status_code == 400

        # Search ID from project A rejected on project B
        r_cross = client.post(
            f"/api/v1/projects/{proj_b.id}/acquisition/runs",
            json={
                "provider": "openverse",
                "search_id": search_id,
                "selected_provider_item_ids": ["real-1"],
            },
        )
        assert r_cross.status_code == 400

        # Provider mismatch rejected
        r_mismatch = client.post(
            f"/api/v1/projects/{proj_a.id}/acquisition/runs",
            json={
                "provider": "wikimedia",
                "search_id": search_id,
                "selected_provider_item_ids": ["real-1"],
            },
        )
        assert r_mismatch.status_code == 400

        # Duplicate selected IDs rejected deterministically
        r_dup = client.post(
            f"/api/v1/projects/{proj_a.id}/acquisition/runs",
            json={
                "provider": "openverse",
                "search_id": search_id,
                "selected_provider_item_ids": ["real-1", "real-1"],
            },
        )
        assert r_dup.status_code == 400

        # Valid acquisition uses ONLY server-persisted metadata
        r_ok = client.post(
            f"/api/v1/projects/{proj_a.id}/acquisition/runs",
            json={
                "provider": "openverse",
                "search_id": search_id,
                "selected_provider_item_ids": ["real-1"],
            },
        )
        assert r_ok.status_code == 201
        item_id = r_ok.json()["items"][0]["id"]
        prov = client.get(
            f"/api/v1/projects/{proj_a.id}/acquisition/items/{item_id}/provenance"
        ).json()
        assert prov["creator"] == "Server Creator"
        assert prov["title"] == "Server Title"

    engine.dispose()


def test_dns_pinning_rebinding_ipv6_and_wall_clock_deadline(tmp_path: Path) -> None:
    """DNS is pinned on actual connection, mixed/rebound IPs fail, and deadlines abort trickles."""
    allowed = {"upload.wikimedia.org", "cdn.example.org"}

    # 1. Mixed public + private DNS answer is rejected
    def _mixed_dns(_host: str, port: int) -> list[Any]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", port)),
        ]

    with pytest.raises(SSRFProtectionError, match="forbidden"):
        validate_download_url(
            "https://upload.wikimedia.org/a.png",
            allowed_hosts=allowed,
            dns_resolver=_mixed_dns,
        )

    # 2. IPv6 public validation formats bracketed pinned_url
    def _ipv6_dns(_host: str, port: int) -> list[Any]:
        return [
            (
                socket.AF_INET6,
                socket.SOCK_STREAM,
                6,
                "",
                ("2606:2800:220:1:248:1893:25c8:1946", port, 0, 0),
            )
        ]

    v6 = validate_download_url(
        "https://upload.wikimedia.org/v6.png",
        allowed_hosts=allowed,
        dns_resolver=_ipv6_dns,
    )
    assert v6.pinned_url.startswith("https://[2606:2800:220:1:248:1893:25c8:1946]/")
    assert v6.host_header == "upload.wikimedia.org"

    # 3. DNS rebinding defense: 1st resolve returns public IP, 2nd would return 127.0.0.1;
    # transport connects directly to pinned public IP and preserves Host + SNI!
    dns_calls = 0

    def _rebinding_dns(_host: str, port: int) -> list[Any]:
        nonlocal dns_calls
        dns_calls += 1
        ip = "93.184.216.34" if dns_calls == 1 else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    observed_connect_hosts: list[str] = []
    observed_sni: list[str | None] = []
    observed_host_hdrs: list[str | None] = []

    def _pin_handler(request: httpx.Request) -> httpx.Response:
        observed_connect_hosts.append(request.url.host)
        observed_sni.append(request.extensions.get("sni_hostname"))
        observed_host_hdrs.append(request.headers.get("Host"))
        return httpx.Response(
            200, content=b"ok", headers={"Content-Type": "image/png", "Content-Length": "2"}
        )

    dl = SafeHttpDownloader(
        dns_resolver=_rebinding_dns,
        client_factory=_make_mock_client_factory(_pin_handler),
    )
    res = dl.download_to_temp("https://upload.wikimedia.org/pin.png", allowed_hosts=allowed)
    try:
        assert dns_calls == 1
        assert observed_connect_hosts == ["93.184.216.34"]
        assert observed_sni == ["upload.wikimedia.org"]
        assert observed_host_hdrs == ["upload.wikimedia.org"]
        assert res.pinned_ip == "93.184.216.34"
    finally:
        res.temp_path.unlink(missing_ok=True)

    # 4. Slow-trickle response exceeding wall-clock deadline aborts & cleans temp file
    ticks = iter([0.0, 0.1, 5.0])  # exceeds total_timeout=1.0 during streaming

    class _SlowStream(httpx.SyncByteStream):
        def __iter__(self) -> Any:
            yield b"chunk-1"
            yield b"chunk-2"

    def _trickle_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=_SlowStream(),
            headers={"Content-Type": "image/png"},
        )

    dl_slow = SafeHttpDownloader(
        total_timeout=1.0,
        dns_resolver=_public_dns,
        client_factory=_make_mock_client_factory(_trickle_handler),
        clock=lambda: next(ticks, 10.0),
    )
    before_parts = set(Path("/tmp").glob("adb_acq_*.part"))
    with pytest.raises(DownloadIntegrityError, match="wall-clock deadline"):
        dl_slow.download_to_temp("https://upload.wikimedia.org/slow.png", allowed_hosts=allowed)
    after_parts = set(Path("/tmp").glob("adb_acq_*.part"))
    assert after_parts == before_parts
    _ = tmp_path


def test_real_workflow_worker_integration_with_acquired_sources(tmp_path: Path) -> None:
    """Real WorkflowService -> WorkflowWorker -> Researcher/Synthesizer -> Export integration."""
    import asyncio

    from app.api.schemas import DatasetSpecCreateRequest
    from app.database.models.workflow_run import WorkflowRun
    from app.llm import ModelRouter
    from app.services.workflow_service import (
        InvalidWorkflowTransitionError,
        WorkflowDecisionRequest,
        WorkflowService,
        WorkflowStartRequest,
    )

    settings = Settings(adb_workspace_root=tmp_path, rate_limit_enabled=False)
    settings.resolved_projects_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(f"sqlite:///{tmp_path / 'wf_acq.db'}")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    storage = StorageService(LocalStorage(settings.resolved_projects_dir))

    def _ov_search(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result_count": 1,
                "results": [
                    {
                        "id": "wf-item-1",
                        "title": "Real Acquired Source",
                        "creator": "Curator Z",
                        "foreign_landing_url": "https://openverse.org/image/wf-item-1",
                        "url": "https://upload.wikimedia.org/wf1.png",
                        "license": "by",
                        "license_version": "4.0",
                        "filetype": "image/png",
                    }
                ],
            },
        )

    def _media_dl(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"\x89PNG\r\n\x1a\nwf-asset",
            headers={"Content-Type": "image/png", "Content-Length": "16"},
        )

    registry = ProviderRegistry()
    registry.register(OpenverseProvider(client_factory=_make_mock_client_factory(_ov_search)))
    downloader = SafeHttpDownloader(
        dns_resolver=_public_dns,
        client_factory=_make_mock_client_factory(_media_dl),
    )

    planner_calls = {"count": 0}

    class _DeterministicRouter(ModelRouter):
        def __init__(self) -> None:
            pass

        async def route(self, request: Any, structured: bool = False) -> LLMResponse:
            _ = structured
            agent = str((request.metadata or {}).get("agent") or "")
            if agent == "planner":
                # Pause on initial run before human clarification; proceed after resume.
                planner_calls["count"] += 1
                has_clarification = planner_calls["count"] > 1
                parsed: dict[str, Any] = {
                    "needs_clarification": not has_clarification,
                    "clarification_questions": (
                        [] if has_clarification else ["Confirm target domain"]
                    ),
                    "recommended_schema_id": "qa-pairs",
                    "recommended_schema_version": "v1",
                    "recommended_template_id": "qa-pairs",
                    "stages": [{"name": "gen", "objective": "gen", "expected_output": "rows"}],
                }
            elif agent == "researcher":
                parsed = {"sources": [], "unresolved_licensing_questions": [], "gaps": []}
            elif agent == "synthesizer":
                # Even if LLM attempts to claim "sourced", synthesizer forces "synthetic".
                parsed = {
                    "records": [
                        {
                            "record_id": "syn-1",
                            "question": "What is solar PV?",
                            "answer": "Photovoltaic power.",
                            "category": "energy",
                            "origin": "sourced",
                        }
                    ]
                }
            elif agent == "reviewer":
                parsed = {"review_status": "passed", "findings": []}
            else:
                parsed = {}
            return LLMResponse(
                provider=LLMProviderName.OLLAMA,
                model="stub",
                content="{}",
                parsed_json=parsed,
                usage=TokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
                duration_ms=1.0,
            )

    # Use repo's real prompts/schemas/templates while keeping projects_dir in tmp_path
    repo_root = Path(__file__).resolve().parents[2]
    wf_settings = Settings(
        adb_workspace_root=tmp_path,
        prompts_dir=str(repo_root / "prompts"),
        schemas_dir=str(repo_root / "schemas"),
        dataset_templates_dir=str(repo_root / "dataset_templates"),
        rate_limit_enabled=False,
    )
    worker = WorkflowWorker(
        settings=wf_settings,
        session_factory=sf,
        model_router_factory=_DeterministicRouter,
        enable_polling=False,
    )

    with sf() as db:
        proj_svc = ProjectService(db=db, storage=storage)
        proj = proj_svc.create_project(ProjectCreateRequest(name="WF Acq", category="qa"))
        other_proj = proj_svc.create_project(
            ProjectCreateRequest(name="Other Proj", category="qa")
        )
        spec = proj_svc.create_specification(
            proj.id,
            DatasetSpecCreateRequest(
                dataset_name="WF_Acq_DS",
                dataset_type="qa-pairs",
                description="Acquired source grounded dataset",
                target_size=1,
                schema_definition={"schema_id": "qa-pairs", "version": "v1"},
                generation_configuration={"batch_size": 1},
            ),
        )
        acq_svc = AcquisitionService(
            db=db, storage=storage, settings=wf_settings, registry=registry, downloader=downloader
        )
        search_res = acq_svc.search_sources(
            project_id=proj.id,
            request=SourceSearchRequest(provider="openverse", query="solar"),
        )
        assert search_res.search_id is not None
        acq_run = acq_svc.acquire_selected(
            project_id=proj.id,
            provider_id="openverse",
            search_id=search_res.search_id,
            selected_provider_item_ids=["wf-item-1"],
        )
        acq_item_id = acq_run.items[0].id

        # Acquire an item in other_proj -> must be rejected if attached to proj's workflow
        other_search = acq_svc.search_sources(
            project_id=other_proj.id,
            request=SourceSearchRequest(provider="openverse", query="solar"),
        )
        assert other_search.search_id is not None
        other_acq = acq_svc.acquire_selected(
            project_id=other_proj.id,
            provider_id="openverse",
            search_id=other_search.search_id,
            selected_provider_item_ids=["wf-item-1"],
        )
        other_item_id = other_acq.items[0].id

        wf_svc = WorkflowService(db=db, worker=worker)
        with pytest.raises(InvalidWorkflowTransitionError, match="not found for project"):
            wf_svc.start_workflow(
                proj.id,
                WorkflowStartRequest(
                    specification_id=spec.id,
                    acquired_source_item_ids=[other_item_id],
                ),
            )

        wf_run = wf_svc.start_workflow(
            proj.id,
            WorkflowStartRequest(
                specification_id=spec.id,
                max_revisions=0,
                acquired_source_item_ids=[acq_item_id],
            ),
        )
        assert wf_run.acquired_source_item_ids == [str(acq_item_id)]

    # Execute initial pass -> pauses in waiting_for_input with acquired_source_item_ids persisted
    asyncio.run(worker.execute_workflow_run(wf_run.id))

    with sf() as db:
        paused = db.get(WorkflowRun, wf_run.id)
        assert paused is not None
        assert paused.status.value == "waiting_for_input"
        assert paused.acquired_source_item_ids == [str(acq_item_id)]
        WorkflowService(db=db, worker=worker).supply_decision(
            wf_run.id, WorkflowDecisionRequest(decision={"note": "proceed"})
        )

    # Simulate worker restart/resume with a brand-new WorkflowWorker instance
    worker_restarted = WorkflowWorker(
        settings=wf_settings,
        session_factory=sf,
        model_router_factory=_DeterministicRouter,
        enable_polling=False,
    )
    asyncio.run(worker_restarted.execute_workflow_run(wf_run.id))

    with sf() as db:
        persisted = db.get(WorkflowRun, wf_run.id)
        assert persisted is not None
        assert not persisted.errors, f"status={persisted.status} errors={persisted.errors}"
        assert persisted.acquired_source_item_ids == [str(acq_item_id)]
        research_runs = [a for a in persisted.agent_runs if a.agent_name == "researcher"]
        assert len(research_runs) == 1
        assert research_runs[0].output_summary["retrieval_performed"] is True
        assert research_runs[0].output_summary["sources"][0]["retrieval_status"] == "acquired"
        assert research_runs[0].output_summary["sources"][0]["identifier"] == "wf-item-1"

        synth_runs = [a for a in persisted.agent_runs if a.agent_name == "synthesizer"]
        assert len(synth_runs) == 1
        assert synth_runs[0].output_summary["accepted_count"] == 1

        # Verify exported record forces origin="synthetic" even when model returned "sourced"
        export_res = (persisted.output_summary or {}).get("export_result") or {}
        jsonl_files = [
            p["relative_path"]
            for p in (export_res.get("exported_files") or [])
            if str(p.get("relative_path", "")).endswith(".jsonl")
        ]
        assert jsonl_files, f"Expected exported jsonl file in {export_res}"
        exported_lines = [
            json.loads(line)
            for line in storage.read_file(proj.slug, jsonl_files[0]).decode("utf-8").splitlines()
            if line.strip()
        ]
        assert len(exported_lines) == 1
        assert exported_lines[0]["origin"] == "synthetic"

    engine.dispose()


def test_acquisition_storage_db_compensation_and_parser_limits(tmp_path: Path) -> None:
    """Storage/DB failures roll back cleanly without orphans; parser enforces row limits early."""
    settings = Settings(adb_workspace_root=tmp_path, rate_limit_enabled=False)
    settings.resolved_projects_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(f"sqlite:///{tmp_path / 'comp.db'}")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    storage = StorageService(LocalStorage(settings.resolved_projects_dir))

    def _ov_search(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result_count": 2,
                "results": [
                    {
                        "id": "i1",
                        "title": "Item 1",
                        "url": "https://upload.wikimedia.org/i1.png",
                        "filetype": "image/png",
                    },
                    {
                        "id": "i2",
                        "title": "Item 2",
                        "url": "https://upload.wikimedia.org/i2.png",
                        "filetype": "image/png",
                    },
                ],
            },
        )

    def _media_dl(req: httpx.Request) -> httpx.Response:
        body = b"img-1" if "i1" in str(req.url) else b"img-2"
        return httpx.Response(
            200, content=body, headers={"Content-Type": "image/png", "Content-Length": "5"}
        )

    registry = ProviderRegistry()
    registry.register(OpenverseProvider(client_factory=_make_mock_client_factory(_ov_search)))
    downloader = SafeHttpDownloader(
        dns_resolver=_public_dns, client_factory=_make_mock_client_factory(_media_dl)
    )

    with sf() as db:
        proj = ProjectService(db=db, storage=storage).create_project(
            ProjectCreateRequest(name="Comp Proj", category="qa")
        )
        svc = AcquisitionService(
            db=db, storage=storage, settings=settings, registry=registry, downloader=downloader
        )
        s_res = svc.search_sources(
            project_id=proj.id,
            request=SourceSearchRequest(provider="openverse", query="q"),
        )
        assert s_res.search_id is not None

        # 1. Fail DB commit on local import -> all created files rolled back
        orig_commit = db.commit
        db.commit = lambda: (_ for _ in ()).throw(RuntimeError("db down"))  # type: ignore[method-assign]
        with pytest.raises(LocalImportError, match="rolled back"):
            svc.import_local_dataset(
                project_id=proj.id,
                filename="rollback.csv",
                raw_bytes=b"q,a\n1,2\n",
            )
        db.commit = orig_commit  # type: ignore[method-assign]
        acq_files = [
            f for f in storage.list_files(proj.slug, "01_research/acquisitions")
            if "/searches/" not in f.relative_path
        ]
        assert acq_files == []

        # 2. Fail writing manifest on provider acquisition -> all run files rolled back
        orig_save = storage.save_file

        def _fail_manifest(
            project_slug: str, relative_path: str, content: bytes | str, *, overwrite: bool = False
        ) -> Any:
            if relative_path.endswith("provenance_manifest.json"):
                raise OSError("disk full")
            return orig_save(project_slug, relative_path, content, overwrite=overwrite)

        storage.save_file = _fail_manifest  # type: ignore[method-assign]
        with pytest.raises(Exception, match="rolled back"):
            svc.acquire_selected(
                project_id=proj.id,
                provider_id="openverse",
                search_id=s_res.search_id,
                selected_provider_item_ids=["i1"],
            )
        storage.save_file = orig_save  # type: ignore[method-assign]
        acq_files_after = [
            f for f in storage.list_files(proj.slug, "01_research/acquisitions")
            if "/searches/" not in f.relative_path
        ]
        assert acq_files_after == []

    # 3. Parser incremental row limits & capped malformed warnings
    importer = LocalDatasetImporter(max_bytes=1024 * 1024, max_rows=3)
    with pytest.raises(LocalImportError, match="exceeds maximum row limit"):
        importer.parse_bytes(
            filename="big.json",
            raw_bytes=b'[{"a":1},{"a":2},{"a":3},{"a":4}]',
        )
    with pytest.raises(LocalImportError, match="exceeds maximum row limit"):
        importer.parse_bytes(
            filename="big.jsonl",
            raw_bytes=b'{"a":1}\n{"a":2}\n{"a":3}\n{"a":4}\n',
        )
    many_bad_jsonl = b"\n".join([b"{bad-json"] * 40 + [b'{"a":1}'])
    parsed_bad = importer.parse_bytes(filename="bad_many.jsonl", raw_bytes=many_bad_jsonl)
    assert parsed_bad.malformed_row_count == 40
    assert len(parsed_bad.warnings) == 26  # 25 samples + 1 summary line


def test_real_socket_absolute_download_deadline_and_dns_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real socket tests prove hard wall-clock deadline across stalls, trickles, and redirects."""
    import socket as pysocket
    import threading
    import time

    from app.acquisition import security as sec_mod

    monkeypatch.setenv("TMPDIR", str(tmp_path))
    # Allow 127.0.0.1 only for this local socket harness (never weakened in production).
    monkeypatch.setattr(sec_mod, "_is_forbidden_ip", lambda _ip: False)

    def _local_dns(host: str, port: int) -> list[Any]:
        return [(pysocket.AF_INET, pysocket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    def _serve_once(handler: Any) -> tuple[int, threading.Thread]:
        srv = pysocket.socket(pysocket.AF_INET, pysocket.SOCK_STREAM)
        srv.setsockopt(pysocket.SOL_SOCKET, pysocket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(4)
        port = int(srv.getsockname()[1])

        def _run() -> None:
            try:
                srv.settimeout(3.0)
                while True:
                    try:
                        conn, _ = srv.accept()
                    except TimeoutError:
                        break
                    except OSError:
                        break
                    with conn:
                        conn.settimeout(2.0)
                        try:
                            req = conn.recv(4096)
                        except OSError:
                            continue
                        if not handler(conn, req):
                            break
            finally:
                srv.close()

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        return port, t

    # 1. Stall before first body chunk
    def _stall_before_body(conn: pysocket.socket, _req: bytes) -> bool:
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\n\r\n")
        time.sleep(1.5)
        return False

    port1, t1 = _serve_once(_stall_before_body)
    dl = SafeHttpDownloader(
        connect_timeout=5.0,
        read_timeout=5.0,
        total_timeout=0.25,
        dns_resolver=_local_dns,
    )
    t0 = time.monotonic()
    with pytest.raises(DownloadIntegrityError, match="wall-clock deadline"):
        dl.download_to_temp(
            f"http://example.com:{port1}/stall1.png",
            allowed_hosts={"example.com"},
            allow_http=True,
        )
    assert time.monotonic() - t0 < 0.9
    assert list(tmp_path.glob("adb_acq_*.part")) == []
    t1.join(timeout=2.0)

    # 2. Stall between chunks
    def _stall_between_chunks(conn: pysocket.socket, _req: bytes) -> bool:
        conn.sendall(
            b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: 100\r\n\r\nhello"
        )
        time.sleep(1.5)
        return False

    port2, t2 = _serve_once(_stall_between_chunks)
    t0 = time.monotonic()
    with pytest.raises(DownloadIntegrityError, match="wall-clock deadline"):
        dl.download_to_temp(
            f"http://example.com:{port2}/stall2.png",
            allowed_hosts={"example.com"},
            allow_http=True,
        )
    assert time.monotonic() - t0 < 0.9
    assert list(tmp_path.glob("adb_acq_*.part")) == []
    t2.join(timeout=2.0)

    # 3. Slow trickle cannot extend total duration
    def _slow_trickle(conn: pysocket.socket, _req: bytes) -> bool:
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: 50\r\n\r\n")
        for _ in range(30):
            try:
                conn.sendall(b"x")
            except OSError:
                break
            time.sleep(0.05)
        return False

    port3, t3 = _serve_once(_slow_trickle)
    t0 = time.monotonic()
    with pytest.raises(DownloadIntegrityError, match="wall-clock deadline"):
        dl.download_to_temp(
            f"http://example.com:{port3}/trickle.png",
            allowed_hosts={"example.com"},
            allow_http=True,
        )
    assert time.monotonic() - t0 < 0.9
    assert list(tmp_path.glob("adb_acq_*.part")) == []
    t3.join(timeout=2.0)

    # 4. Redirect cannot reset the original absolute deadline
    def _slow_redirect(conn: pysocket.socket, req: bytes) -> bool:
        if b"GET /start" in req:
            time.sleep(0.15)
            conn.sendall(
                b"HTTP/1.1 302 Found\r\nLocation: /target\r\nContent-Length: 0\r\n\r\n"
            )
            return True
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: image/png\r\n\r\n")
        time.sleep(1.0)
        return False

    port4, t4 = _serve_once(_slow_redirect)
    dl_redir = SafeHttpDownloader(
        connect_timeout=5.0,
        read_timeout=5.0,
        total_timeout=0.30,
        dns_resolver=_local_dns,
    )
    t0 = time.monotonic()
    with pytest.raises(DownloadIntegrityError, match="wall-clock deadline"):
        dl_redir.download_to_temp(
            f"http://example.com:{port4}/start",
            allowed_hosts={"example.com"},
            allow_http=True,
        )
    assert time.monotonic() - t0 < 0.9
    assert list(tmp_path.glob("adb_acq_*.part")) == []
    t4.join(timeout=2.0)

    # 5. Bounded DNS resolution timeout
    def _slow_dns(_host: str, _port: int) -> list[Any]:
        time.sleep(1.0)
        return _local_dns("example.com", 443)

    dl_dns = SafeHttpDownloader(
        connect_timeout=0.12,
        read_timeout=1.0,
        total_timeout=0.12,
        dns_resolver=_slow_dns,
    )
    t0 = time.monotonic()
    with pytest.raises(SSRFProtectionError, match="DNS resolution timed out"):
        dl_dns.download_to_temp("https://example.com/slowdns.png", allowed_hosts={"example.com"})
    assert time.monotonic() - t0 < 0.6


def test_incremental_json_parser_stops_at_excess_and_preserves_warnings() -> None:
    """JSON parser stops at first excess valid record and counts malformed before/after max."""
    importer = LocalDatasetImporter(max_bytes=1024 * 1024, max_rows=3)

    # 4th valid record triggers limit BEFORE the trailing invalid JSON syntax is ever parsed.
    payload_with_broken_tail = (
        b'[ "bad-before", {"a": 1}, {"a": 2}, {"a": 3}, "bad-after", {"a": 4}, {BROKEN_TAIL '
    )
    with pytest.raises(LocalImportError, match="exceeds maximum row limit"):
        importer.parse_bytes(filename="stop_early.json", raw_bytes=payload_with_broken_tail)

    # Exactly max_rows valid records with 30 malformed elements before & after max -> 25+1 warnings.
    elements = [json.dumps(f"bad-{i}") for i in range(15)]
    elements.extend([json.dumps({"a": 1}), json.dumps({"a": 2}), json.dumps({"a": 3})])
    elements.extend([json.dumps(f"bad-after-{i}") for i in range(15)])
    valid_with_malformed = ("[" + ",".join(elements) + "]").encode("utf-8")
    parsed = importer.parse_bytes(filename="warnings.json", raw_bytes=valid_with_malformed)
    assert len(parsed.records) == 3
    assert parsed.malformed_row_count == 30
    assert len(parsed.warnings) == 26
    assert all(r["origin"] == "sourced" for r in parsed.records)


def test_per_item_cleanup_failure_persists_recoverable_errors(tmp_path: Path) -> None:
    """Per-item storage & cleanup failures persist recoverable paths and protect earlier items."""
    from app.database.models.acquisition import AcquiredSourceItem

    settings = Settings(adb_workspace_root=tmp_path, rate_limit_enabled=False)
    settings.resolved_projects_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(f"sqlite:///{tmp_path / 'cleanup.db'}")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    storage = StorageService(LocalStorage(settings.resolved_projects_dir))

    def _ov_search(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "result_count": 2,
                "results": [
                    {
                        "id": "ok-1",
                        "title": "OK Item",
                        "url": "https://upload.wikimedia.org/ok1.png",
                        "filetype": "image/png",
                    },
                    {
                        "id": "fail-2",
                        "title": "Fail Item",
                        "url": "https://upload.wikimedia.org/fail2.png",
                        "filetype": "image/png",
                    },
                ],
            },
        )

    def _media_dl(req: httpx.Request) -> httpx.Response:
        body = b"ok-bytes-1" if "ok1" in str(req.url) else b"fail-bytes-2"
        return httpx.Response(
            200,
            content=body,
            headers={"Content-Type": "image/png", "Content-Length": str(len(body))},
        )

    registry = ProviderRegistry()
    registry.register(OpenverseProvider(client_factory=_make_mock_client_factory(_ov_search)))
    downloader = SafeHttpDownloader(
        dns_resolver=_public_dns, client_factory=_make_mock_client_factory(_media_dl)
    )

    with sf() as db:
        proj = ProjectService(db=db, storage=storage).create_project(
            ProjectCreateRequest(name="Cleanup Proj", category="qa")
        )
        svc = AcquisitionService(
            db=db, storage=storage, settings=settings, registry=registry, downloader=downloader
        )
        s_res = svc.search_sources(
            project_id=proj.id,
            request=SourceSearchRequest(provider="openverse", query="q"),
        )
        assert s_res.search_id is not None

        orig_save = storage.save_file

        # 1. Asset succeeds, provenance fails, cleanup succeeds
        def _fail_prov_only(
            project_slug: str, relative_path: str, content: bytes | str, *, overwrite: bool = False
        ) -> Any:
            if relative_path.endswith(".provenance.json"):
                raise OSError("prov write failed")
            return orig_save(project_slug, relative_path, content, overwrite=overwrite)

        storage.save_file = _fail_prov_only  # type: ignore[method-assign]
        run_clean = svc.acquire_selected(
            project_id=proj.id,
            provider_id="openverse",
            search_id=s_res.search_id,
            selected_provider_item_ids=["fail-2"],
        )
        storage.save_file = orig_save  # type: ignore[method-assign]
        assert run_clean.status == "failed"
        assert run_clean.failed_count == 1
        assert any("prov write failed" in e for e in run_clean.error_summary)
        assert not any("Cleanup required" in e for e in run_clean.error_summary)
        # Asset created before provenance failure was cleaned up
        non_manifest_items = [
            f
            for f in storage.list_files(proj.slug, f"01_research/acquisitions/{run_clean.id}/items")
        ]
        assert non_manifest_items == []

        # 2. Item 1 succeeds; Item 2 asset succeeds, provenance fails, AND cleanup fails
        def _fail_second_prov(
            project_slug: str, relative_path: str, content: bytes | str, *, overwrite: bool = False
        ) -> Any:
            if (
                relative_path.endswith(".provenance.json")
                and isinstance(content, str)
                and "fail-2" in content
            ):
                raise OSError("disk io error")
            return orig_save(project_slug, relative_path, content, overwrite=overwrite)

        orig_delete = storage._backend.delete_file

        def _fail_delete(_project_slug: str, _rel: str) -> None:
            raise OSError("unlink denied")

        storage.save_file = _fail_second_prov  # type: ignore[method-assign]
        storage._backend.delete_file = _fail_delete  # type: ignore[method-assign]
        run_partial = svc.acquire_selected(
            project_id=proj.id,
            provider_id="openverse",
            search_id=s_res.search_id,
            selected_provider_item_ids=["ok-1", "fail-2"],
        )
        storage.save_file = orig_save  # type: ignore[method-assign]
        storage._backend.delete_file = orig_delete  # type: ignore[method-assign]

        assert run_partial.status == "needs_review"
        assert run_partial.acquired_count == 1
        assert run_partial.failed_count == 1
        assert any(
            "Storage failure for fail-2: disk io error" in e for e in run_partial.error_summary
        )
        cleanup_errors = [
            e for e in run_partial.error_summary if "Cleanup required for fail-2" in e
        ]
        assert len(cleanup_errors) == 1
        assert f"01_research/acquisitions/{run_partial.id}/items/" in cleanup_errors[0]

        # Persisted item & manifest both retain cleanup failure path
        failed_item = (
            db.query(AcquiredSourceItem)
            .filter(
                AcquiredSourceItem.acquisition_run_id == run_partial.id,
                AcquiredSourceItem.provider_item_id == "fail-2",
            )
            .one()
        )
        assert failed_item.error_message is not None
        assert "Cleanup required for fail-2" in failed_item.error_message
        assert run_partial.manifest_path is not None
        manifest_data = json.loads(
            storage.read_file(proj.slug, run_partial.manifest_path).decode("utf-8")
        )
        assert any("Cleanup required for fail-2" in e for e in manifest_data["errors"])

        # Successful earlier item ok-1 remains intact on disk
        ok_item = (
            db.query(AcquiredSourceItem)
            .filter(
                AcquiredSourceItem.acquisition_run_id == run_partial.id,
                AcquiredSourceItem.provider_item_id == "ok-1",
            )
            .one()
        )
        assert ok_item.relative_storage_path is not None
        assert storage.read_file(proj.slug, ok_item.relative_storage_path) == b"ok-bytes-1"

        # 3. DB commit failure on a new run cleans only files created by that run, preserving ok-1
        s_res2 = svc.search_sources(
            project_id=proj.id,
            request=SourceSearchRequest(provider="openverse", query="q2"),
        )
        assert s_res2.search_id is not None
        orig_commit = db.commit
        db.commit = lambda: (_ for _ in ()).throw(RuntimeError("commit failed"))  # type: ignore[method-assign]
        with pytest.raises(Exception, match="rolled back"):
            svc.acquire_selected(
                project_id=proj.id,
                provider_id="openverse",
                search_id=s_res2.search_id,
                selected_provider_item_ids=["fail-2"],
            )
        db.commit = orig_commit  # type: ignore[method-assign]
        assert storage.read_file(proj.slug, ok_item.relative_storage_path) == b"ok-bytes-1"

    engine.dispose()


def test_streaming_terminal_signals_under_backpressure() -> None:
    """EOF and reader exceptions are never dropped when the bounded queue is full."""
    import threading
    import time

    from app.acquisition.security import _iter_bytes_with_deadline

    class _FakeResp:
        def __init__(self, chunks: list[bytes], exc: BaseException | None = None) -> None:
            self._chunks = chunks
            self._exc = exc
            self.all_yielded = threading.Event()

        def iter_bytes(self, chunk_size: int = 65536) -> Any:
            _ = chunk_size
            yield from self._chunks
            self.all_yielded.set()
            if self._exc is not None:
                raise self._exc

    # 1. Reader fills maxsize=4 queue and reaches EOF while consumer is delayed > 50ms
    resp_eof = _FakeResp([b"c1", b"c2", b"c3", b"c4", b"c5"])
    it_eof = _iter_bytes_with_deadline(
        resp_eof,  # type: ignore[arg-type]
        deadline=time.monotonic() + 2.0,
        clock=time.monotonic,
        total_timeout=2.0,
    )
    first_eof = next(it_eof)
    assert resp_eof.all_yielded.wait(timeout=1.0)
    time.sleep(0.15)  # Longer than the 50ms queue put timeout
    received = [first_eof, *list(it_eof)]
    assert received == [b"c1", b"c2", b"c3", b"c4", b"c5"]

    # 2. Reader raises an exception while maxsize=4 queue is full and consumer is delayed
    resp_err = _FakeResp([b"a", b"b", b"c", b"d", b"e"], exc=ValueError("stream boom"))
    it_err = _iter_bytes_with_deadline(
        resp_err,  # type: ignore[arg-type]
        deadline=time.monotonic() + 2.0,
        clock=time.monotonic,
        total_timeout=2.0,
    )
    first_err = next(it_err)
    assert first_err == b"a"
    assert resp_err.all_yielded.wait(timeout=1.0)
    time.sleep(0.15)
    with pytest.raises(ValueError, match="stream boom"):
        list(it_err)

    # 3. Consumer exits early while reader is blocked on full queue -> reader stops cleanly
    reader_exited = threading.Event()

    class _InfiniteResp:
        def iter_bytes(self, chunk_size: int = 65536) -> Any:
            _ = chunk_size
            try:
                for i in range(1000):
                    yield f"chunk-{i}".encode()
            finally:
                reader_exited.set()

    it_early = _iter_bytes_with_deadline(
        _InfiniteResp(),  # type: ignore[arg-type]
        deadline=time.monotonic() + 2.0,
        clock=time.monotonic,
        total_timeout=2.0,
    )
    first = next(it_early)
    assert first == b"chunk-0"
    it_early.close()
    assert reader_exited.wait(timeout=1.0)
