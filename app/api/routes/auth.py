"""认证：注册（创建企业空间）、登录、当前用户、修改密码。"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, client_ip, get_current_user, get_db, get_settings_dep
from app.config import Settings
from app.core.security import create_access_token, hash_password, verify_password
from app.db.models import Tenant, User, new_id, utcnow
from app.schemas.auth import (
    AuthResponse,
    LoginRequest,
    MeOut,
    PasswordChangeRequest,
    RegisterRequest,
    UserOut,
)
from app.services.audit import record_audit

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["认证"])


def _slugify(name: str) -> str:
    import re

    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:40] or "tenant"


async def _unique_slug(db: AsyncSession, name: str) -> str:
    base = _slugify(name)
    slug = base
    for _ in range(5):
        exists = await db.scalar(select(Tenant.id).where(Tenant.slug == slug))
        if not exists:
            return slug
        slug = f"{base}-{new_id()[:6]}"
    return f"{base}-{new_id()[:10]}"


def _auth_payload(settings: Settings, user: User, tenant_name: str = "") -> dict:
    token, expires_in = create_access_token(settings, user_id=user.id, tenant_id=user.tenant_id, role=user.role)
    payload = UserOut.model_validate(user).model_copy(update={"tenant_name": tenant_name})
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user": payload.model_dump(),
    }


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def register(
    body: RegisterRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    if not settings.allow_registration:
        raise HTTPException(status_code=403, detail="当前企业已关闭自助注册，请联系管理员开通账号")

    email = body.email.strip().lower()
    if await db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(status_code=409, detail="该邮箱已注册")

    tenant = Tenant(name=body.tenant_name.strip(), slug=await _unique_slug(db, body.tenant_name))
    db.add(tenant)
    await db.flush()

    user = User(
        tenant_id=tenant.id,
        email=email,
        hashed_password=hash_password(body.password),
        display_name=body.display_name.strip() or email.split("@")[0],
        role="owner",
    )
    db.add(user)
    await record_audit(
        db,
        action="auth.register",
        tenant_id=tenant.id,
        user_id=user.id,
        resource_type="user",
        resource_id=user.id,
        ip=client_ip(request),
        detail={"tenant": tenant.name},
    )
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail="该邮箱已注册") from exc

    await db.refresh(user)
    logger.info("新企业注册: %s (%s)", tenant.name, email)
    return _auth_payload(settings, user, tenant.name)


@router.post("/login", response_model=AuthResponse)
async def login(
    body: LoginRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> dict:
    email = body.email.strip().lower()
    user = await db.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(body.password, user.hashed_password):
        await record_audit(
            db,
            action="auth.login",
            user_id=user.id if user else None,
            status="denied",
            ip=client_ip(request),
            detail={"email": email},
        )
        await db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="邮箱或密码错误")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="账号已被停用")

    user.last_login_at = utcnow()
    await record_audit(
        db,
        action="auth.login",
        tenant_id=user.tenant_id,
        user_id=user.id,
        ip=client_ip(request),
    )
    await db.commit()
    await db.refresh(user)
    tenant_name = await db.scalar(select(Tenant.name).where(Tenant.id == user.tenant_id)) or ""
    return _auth_payload(settings, user, tenant_name)


@router.get("/me", response_model=MeOut)
async def me(user: CurrentUser = Depends(get_current_user)) -> MeOut:
    return MeOut(
        id=user.id,
        tenant_id=user.tenant_id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        is_active=user.is_active,
        created_at=user.created_at,
        tenant_name=user.tenant_name,
    )


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    body: PasswordChangeRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    record = await db.get(User, user.id)
    if record is None:
        raise HTTPException(status_code=404, detail="用户不存在")
    if not verify_password(body.old_password, record.hashed_password):
        raise HTTPException(status_code=400, detail="原密码不正确")
    record.hashed_password = hash_password(body.new_password)
    await record_audit(
        db,
        action="auth.password_change",
        tenant_id=user.tenant_id,
        user_id=user.id,
        ip=client_ip(request),
    )
    await db.commit()
