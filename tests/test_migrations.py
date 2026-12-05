"""Alembic 迁移校验：迁移必须能建出与模型一致的 schema（SQLite 上验证）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

from app.config import BASE_DIR, get_settings
from app.db.models import Base

MIGRATIONS_DIR = BASE_DIR / "migrations"


@pytest.fixture
def alembic_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    db_path = tmp_path / "migrated.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("ENVIRONMENT", "test")
    get_settings.cache_clear()
    cfg = Config(str(BASE_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    yield cfg
    get_settings.cache_clear()


def test_upgrade_head_creates_all_model_tables(alembic_config: Config, tmp_path: Path) -> None:
    command.upgrade(alembic_config, "head")

    db_path = tmp_path / "migrated.db"
    assert db_path.exists()
    conn = sqlite3.connect(db_path)
    try:
        tables = {row[0] for row in conn.execute("select name from sqlite_master where type='table'")}
        versions = list(conn.execute("select version_num from alembic_version"))
    finally:
        conn.close()

    assert versions, "迁移后 alembic_version 应记录版本"
    missing = set(Base.metadata.tables) - tables
    assert not missing, f"迁移缺少表：{sorted(missing)}"


def test_downgrade_then_upgrade_is_repeatable(alembic_config: Config) -> None:
    command.upgrade(alembic_config, "head")
    command.downgrade(alembic_config, "base")
    command.upgrade(alembic_config, "head")


def test_migration_url_env_overrides_app_database_url(
    alembic_config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """应用账号只有 DML 权限时，迁移用 MIGRATION_DATABASE_URL 指向 owner 库。"""
    owner_db = tmp_path / "owner.db"
    monkeypatch.setenv("MIGRATION_DATABASE_URL", f"sqlite+aiosqlite:///{owner_db.as_posix()}")

    command.upgrade(alembic_config, "head")

    assert owner_db.exists(), "迁移应写到 MIGRATION_DATABASE_URL 指向的库"
    assert not (tmp_path / "migrated.db").exists(), "应用库不应被创建"
