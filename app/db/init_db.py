"""首次启动初始化：建表 + 创建默认租户与管理员账号（幂等）。"""

from __future__ import annotations

import logging
import re

from sqlalchemy import select

from app.config import Settings
from app.core.security import hash_password
from app.db.models import Tenant, User
from app.db.session import Database

logger = logging.getLogger(__name__)


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:48] or "default"


async def init_database(db: Database, settings: Settings) -> None:
    await db.create_all()

    async with db.session() as session:
        existing = (await session.execute(select(Tenant).limit(1))).scalar_one_or_none()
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
