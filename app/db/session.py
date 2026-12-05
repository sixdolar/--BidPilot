"""数据库连接：async SQLAlchemy 2.0，SQLite 与 PostgreSQL 双后端。

- SQLite：开发/单机默认，连接级 PRAGMA 打开外键与 WAL；
- PostgreSQL：生产推荐，用 asyncpg 驱动，连接池参数来自配置；
- 建表策略：开发/测试可 `create_all`，生产只跑 Alembic 迁移（见 migrations/）。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.db.models import Base


def _sqlite_pragmas(dbapi_connection: Any, _record: Any) -> None:
    """SQLite 默认不校验外键，这里显式开启并启用 WAL 提升并发读性能。"""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
    finally:
        cursor.close()


class Database:
    def __init__(
        self,
        url: str,
        echo: bool = False,
        *,
        pool_size: int = 5,
        max_overflow: int = 10,
        **engine_kwargs: Any,
    ) -> None:
        self.is_sqlite = url.startswith("sqlite")
        if self.is_sqlite:
            engine_kwargs.setdefault("connect_args", {"check_same_thread": False})
        else:
            # AsyncAdaptedQueuePool：预检断链、限制池大小，防止副本数 × pool 压垮 PG
            engine_kwargs.setdefault("pool_pre_ping", True)
            engine_kwargs.setdefault("pool_size", pool_size)
            engine_kwargs.setdefault("max_overflow", max_overflow)
            engine_kwargs.setdefault("pool_recycle", 1800)
        self.url = url
        self.engine = create_async_engine(url, echo=echo, **engine_kwargs)
        if self.is_sqlite:
            event.listens_for(self.engine.sync_engine, "connect")(_sqlite_pragmas)
        self.sessionmaker = async_sessionmaker(self.engine, expire_on_commit=False)

    async def create_all(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def drop_all(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)

    async def ping(self) -> bool:
        async with self.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True

    async def dispose(self) -> None:
        await self.engine.dispose()

    def session(self) -> AsyncSession:
        return self.sessionmaker()


async def session_scope(db: Database) -> AsyncIterator[AsyncSession]:
    async with db.session() as session:
        yield session
