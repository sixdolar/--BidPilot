"""Alembic 环境：优先用 MIGRATION_DATABASE_URL（owner 账号），否则用应用 DATABASE_URL。

SQLite 用 batch 模式兼容 ALTER。生产上应用账号只有 DML 权限，DDL 交给 owner：
    MIGRATION_DATABASE_URL=postgresql+asyncpg://owner:...@host/db alembic upgrade head

用法：
    alembic upgrade head            # 应用到最新
    alembic revision --autogenerate -m "描述"   # 模型改动后生成迁移
"""

from __future__ import annotations

import asyncio
import os
from logging.config import fileConfig
from urllib.parse import urlsplit

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.config import get_settings
from app.db.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

settings = get_settings()
url = os.environ.get("MIGRATION_DATABASE_URL") or settings.database_url
config.set_main_option("sqlalchemy.url", url)
target_metadata = Base.metadata

IS_SQLITE = urlsplit(url).scheme.startswith("sqlite")


def _configure(**kwargs: object) -> None:
    context.configure(
        target_metadata=target_metadata,
        compare_type=True,
        compare_server_default=True,
        render_as_batch=IS_SQLITE,
        **kwargs,
    )


def run_migrations_offline() -> None:
    _configure(
        url=config.get_main_option("sqlalchemy.url"),
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    _configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
