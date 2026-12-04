"""审计日志：只入队不提交，由调用方与业务写入放在同一事务里。"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditLog


async def record_audit(
    db: AsyncSession,
    *,
    action: str,
    tenant_id: str | None = None,
    user_id: str | None = None,
    resource_type: str = "",
    resource_id: str = "",
    status: str = "ok",
    detail: dict[str, Any] | None = None,
    ip: str = "",
) -> AuditLog:
    entry = AuditLog(
        tenant_id=tenant_id,
        user_id=user_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        status=status,
        detail=detail or {},
        ip=ip,
    )
    db.add(entry)
    await db.flush()
    return entry
