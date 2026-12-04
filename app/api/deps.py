"""FastAPI 依赖：数据库会话、当前用户、权限校验。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.core.rag.embeddings import Embedder
from app.core.security import decode_access_token
from app.db.models import Tenant, User
from app.logging_setup import user_id_var

ROLE_RANK = {"member": 1, "admin": 2, "owner": 3}

_bearer = HTTPBearer(auto_error=False)


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.db.session() as session:
        yield session


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def get_embedder(request: Request) -> Embedder:
    return request.app.state.embedder


@dataclass(slots=True)
class CurrentUser:
    id: str
    tenant_id: str
    tenant_name: str
    email: str
    display_name: str
    role: str
    created_at: datetime
    is_active: bool = True

    @property
    def is_admin(self) -> bool:
        return ROLE_RANK.get(self.role, 0) >= ROLE_RANK["admin"]


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> CurrentUser:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="缺少访问令牌",
            headers={"WWW-Authenticate": "Bearer"},
        )
    payload = decode_access_token(request.app.state.settings, credentials.credentials)
    row = (
        await db.execute(
            select(User, Tenant).join(Tenant, Tenant.id == User.tenant_id).where(User.id == payload.get("sub"))
        )
    ).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户不存在")
    user, tenant = row
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="账号已被停用")
    if not tenant.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="企业空间已被停用")
    user_id_var.set(user.id)
    return CurrentUser(
        id=user.id,
        tenant_id=user.tenant_id,
        tenant_name=tenant.name,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
        created_at=user.created_at,
        is_active=user.is_active,
    )


def require_role(*roles: str):
    """依赖工厂：要求当前用户角色在给定集合内。"""

    async def checker(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if user.role not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="当前角色没有执行该操作的权限",
            )
        return user

    return checker
