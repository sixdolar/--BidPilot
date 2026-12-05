"""首次启动初始化：按配置建表 + 创建默认租户与管理员账号（幂等）。

生产环境不自动建表（settings.should_create_tables=False），schema 由
`alembic upgrade head` 管理；这里只负责 bootstrap 数据。
"""

from __future__ import annotations

import logging
import re

from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.core.security import hash_password
from app.db.models import Tenant, User
from app.db.session import Database

logger = logging.getLogger(__name__)


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:48] or "default"


async def init_database(db: Database, settings: Settings) -> None:
    if settings.should_create_tables:
        await db.create_all()
    else:
        # 生产/显式关闭自动建表：至少验证 schema 可访问，迁移缺失时尽早失败
        await db.ping()
        logger.info("已跳过自动建表（生产模式），schema 由 alembic 迁移负责")

    async with db.session() as session:
        try:
            existing = (await session.execute(select(Tenant).limit(1))).scalar_one_or_none()
        except OperationalError as exc:  # 表不存在：生产忘了跑迁移
            raise RuntimeError("数据库表不存在或 schema 落后，请先执行 `alembic upgrade head`") from exc
        if existing is not None:
            return

        slug = _slugify(settings.bootstrap_tenant_name)
        tenant = Tenant(name=settings.bootstrap_tenant_name, slug=slug)
        session.add(tenant)
        await session.flush()

        admin = User(
            tenant_id=tenant.id,
            email=settings.bootstrap_admin_email.strip().lower(),
            hashed_password=hash_password(settings.bootstrap_admin_password),
            display_name="管理员",
            role="owner",
        )
        session.add(admin)
        await session.commit()

    logger.info(
        "初始化完成：租户=%s，管理员=%s",
        settings.bootstrap_tenant_name,
        settings.bootstrap_admin_email,
    )
    if settings.bootstrap_admin_password == "Admin@123456":
        logger.warning("管理员仍在使用默认密码，请尽快修改 BOOTSTRAP_ADMIN_PASSWORD 并重启")
