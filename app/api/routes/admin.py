"""管理后台 API：成员管理、审计日志、用量概览。"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    ROLE_RANK,
    CurrentUser,
    client_ip,
    get_db,
    require_role,
)
from app.core.security import hash_password
from app.db.models import AuditLog, ChatSession, Document, Message, User
from app.schemas.admin import AdminPasswordReset, AuditOut, StatsOut
from app.schemas.auth import UserCreateRequest, UserOut, UserUpdateRequest
from app.services.audit import record_audit

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin", tags=["管理"])


@router.get("/users", response_model=list[UserOut])
async def list_users(
    user: CurrentUser = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
) -> list[UserOut]:
    rows = (
        await db.execute(select(User).where(User.tenant_id == user.tenant_id).order_by(User.created_at.asc()))
    ).scalars()
    return [UserOut.model_validate(item) for item in rows]


@router.post("/users", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def create_user(
    body: UserCreateRequest,
    request: Request,
    user: CurrentUser = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    role = body.role
    if ROLE_RANK[role] >= ROLE_RANK["admin"] and user.role != "owner":
        raise HTTPException(status_code=403, detail="只有企业所有者可以创建管理员")
    email = body.email.strip().lower()
    if await db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(status_code=409, detail="该邮箱已注册")

    record = User(
        tenant_id=user.tenant_id,
        email=email,
        hashed_password=hash_password(body.password),
        display_name=body.display_name.strip() or email.split("@")[0],
        role=role,
    )
    db.add(record)
    await record_audit(
        db,
        action="admin.user_create",
        tenant_id=user.tenant_id,
        user_id=user.id,
        resource_type="user",
        resource_id=record.id,
        ip=client_ip(request),
        detail={"email": email, "role": role},
    )
    await db.commit()
    await db.refresh(record)
    return UserOut.model_validate(record)


@router.patch("/users/{user_id}", response_model=UserOut)
async def update_user(
    user_id: str,
    body: UserUpdateRequest,
    request: Request,
    user: CurrentUser = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    target = await db.scalar(select(User).where(User.id == user_id, User.tenant_id == user.tenant_id))
    if target is None:
        raise HTTPException(status_code=404, detail="成员不存在")
    if target.role == "owner":
        raise HTTPException(status_code=403, detail="不能修改企业所有者")
    if target.role == "admin" and user.role != "owner":
        raise HTTPException(status_code=403, detail="只有企业所有者可以修改管理员")
    if target.id == user.id and body.is_active is False:
        raise HTTPException(status_code=400, detail="不能停用自己的账号")
    if body.role == "admin" and user.role != "owner":
        raise HTTPException(status_code=403, detail="只有企业所有者可以授予管理员")

    if body.role is not None:
        target.role = body.role
    if body.display_name is not None:
        target.display_name = body.display_name.strip()
    if body.is_active is not None:
        target.is_active = body.is_active
    await record_audit(
        db,
        action="admin.user_update",
        tenant_id=user.tenant_id,
        user_id=user.id,
        resource_type="user",
        resource_id=target.id,
        ip=client_ip(request),
        detail=body.model_dump(exclude_none=True),
    )
    await db.commit()
    await db.refresh(target)
    return UserOut.model_validate(target)


@router.post("/users/{user_id}/password", status_code=status.HTTP_204_NO_CONTENT)
async def reset_password(
    user_id: str,
    body: AdminPasswordReset,
    request: Request,
    user: CurrentUser = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
) -> None:
    target = await db.scalar(select(User).where(User.id == user_id, User.tenant_id == user.tenant_id))
    if target is None:
        raise HTTPException(status_code=404, detail="成员不存在")
    if target.role == "owner" and user.id != target.id:
        raise HTTPException(status_code=403, detail="不能重置企业所有者的密码")
    target.hashed_password = hash_password(body.new_password)
    await record_audit(
        db,
        action="admin.password_reset",
        tenant_id=user.tenant_id,
        user_id=user.id,
        resource_type="user",
        resource_id=target.id,
        ip=client_ip(request),
    )
    await db.commit()


@router.get("/audit", response_model=list[AuditOut])
async def list_audit(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
) -> list[AuditOut]:
    rows = (
        await db.execute(
            select(AuditLog)
            .where(AuditLog.tenant_id == user.tenant_id)
            .order_by(AuditLog.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars()
    return [AuditOut.model_validate(item) for item in rows]


@router.get("/stats", response_model=StatsOut)
async def stats(
    user: CurrentUser = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
) -> StatsOut:
    tenant_id = user.tenant_id

    async def count(model) -> int:
        return int(await db.scalar(select(func.count()).select_from(model).where(model.tenant_id == tenant_id)))

    return StatsOut(
        users=await count(User),
        sessions=await count(ChatSession),
        messages=int(
            await db.scalar(
                select(func.count())
                .select_from(Message)
                .join(ChatSession, ChatSession.id == Message.session_id)
                .where(ChatSession.tenant_id == tenant_id)
            )
        ),
        documents=await count(Document),
    )
