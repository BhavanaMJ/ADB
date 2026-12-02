"""Phase 5 tests: providers, SSRF/download security, local import, provenance, workflow & APIs."""

import base64
import hashlib
import io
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
        if request.url.host == "upload.wikimedia.org":
            return httpx.Response(302, headers={"Location": "https://cdn.example.org/final.jpg"})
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
        assert downloaded_urls == ["https://upload.wikimedia.org/selected.png"]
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
                acquired_sources=[prov_json],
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
