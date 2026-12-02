"""Database model, repository, constraint, and migration tests."""

import uuid
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.base import Base
from app.database.models import (
    DatasetSpecification,
    LLMProviderType,
    ModelConfiguration,
    ProjectStatus,
)
from app.database.repositories import DatasetSpecRepository, ProjectRepository
from app.database.session import create_db_engine


def _make_session(tmp_path: Path) -> Session:
    db_url = f"sqlite:///{tmp_path / 'test.db'}"
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    return Session(engine)


def test_project_and_spec_versioning(tmp_path: Path) -> None:
    """Projects and versioned DatasetSpecifications persist with unique versions."""
    with _make_session(tmp_path) as db:
        proj_repo = ProjectRepository(db)
        spec_repo = DatasetSpecRepository(db)

        project = proj_repo.create(
            name="Medical QA",
            slug="medical-qa",
            category="qa",
            storage_path="/tmp/medical-qa",
            description="Medical dataset",
        )
        db.commit()

        assert project.status == ProjectStatus.DRAFT
        assert project.created_at.tzinfo is not None

        v1 = spec_repo.create_version(
            project_id=project.id,
            dataset_name="MedQA",
            dataset_type="qa-pairs",
            description="Initial spec",
            target_size=100,
        )
        v2 = spec_repo.create_version(
            project_id=project.id,
            dataset_name="MedQA",
            dataset_type="qa-pairs",
            description="Expanded spec",
            target_size=500,
        )
        db.commit()

        assert v1.version == 1
        assert v2.version == 2
        versions = spec_repo.list_by_project(project.id)
        assert [s.version for s in versions] == [2, 1]


def test_unique_slug_and_foreign_key_enforcement(tmp_path: Path) -> None:
    """SQLite enforces unique slugs and foreign keys."""
    with _make_session(tmp_path) as db:
        proj_repo = ProjectRepository(db)
        proj_repo.create(
            name="Alpha",
            slug="alpha",
            category="nlp",
            storage_path="/tmp/alpha",
        )
        db.commit()

        with pytest.raises(IntegrityError):
            proj_repo.create(
                name="Alpha Duplicate",
                slug="alpha",
                category="nlp",
                storage_path="/tmp/alpha2",
            )
            db.commit()
        db.rollback()

        orphan_spec = DatasetSpecification(
            project_id=uuid.uuid4(),
            version=1,
            dataset_name="Orphan",
            dataset_type="qa",
            description="Should fail FK",
        )
        db.add(orphan_spec)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_model_configuration_entity(tmp_path: Path) -> None:
    """ModelConfiguration stores provider and task defaults without secrets."""
    with _make_session(tmp_path) as db:
        cfg = ModelConfiguration(
            provider=LLMProviderType.OPENROUTER,
            model_name="meta-llama/llama-3.1-8b-instruct:free",
            enabled=True,
            default_for_tasks=["RESEARCH"],
            configuration={"temperature": 0.2},
        )
        db.add(cfg)
        db.commit()
        assert cfg.id is not None
        assert cfg.provider == LLMProviderType.OPENROUTER


def test_alembic_migrations_on_fresh_database(tmp_path: Path) -> None:
    """Alembic upgrade head, downgrade -1, and upgrade head succeed on a fresh DB."""
    db_file = tmp_path / "alembic_fresh.db"
    db_url = f"sqlite:///{db_file}"
    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "app/database/migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(alembic_cfg, "head")
    engine = create_db_engine(db_url)
    tables = set(inspect(engine).get_table_names())
    expected_tables = {
        "projects",
        "dataset_specifications",
        "model_configurations",
        "workflow_runs",
        "agent_runs",
        "workflow_events",
        "alembic_version",
    }
    assert expected_tables <= tables

    wf_cols = {c["name"] for c in inspect(engine).get_columns("workflow_runs")}
    assert {"worker_id", "lease_expires_at", "heartbeat_at"} <= wf_cols

    command.downgrade(alembic_cfg, "-1")
    wf_cols_after_down = {c["name"] for c in inspect(engine).get_columns("workflow_runs")}
    assert "worker_id" not in wf_cols_after_down
    assert "workflow_runs" in set(inspect(engine).get_table_names())

    command.downgrade(alembic_cfg, "base")
    tables_after_base = set(inspect(engine).get_table_names())
    assert "projects" not in tables_after_base

    command.upgrade(alembic_cfg, "head")
    tables_after_reup = set(inspect(engine).get_table_names())
    assert "projects" in tables_after_reup
