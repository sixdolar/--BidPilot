"""公司资质库：证书、业绩、人员、财务等事实，供标书资格自查比对。

设计取舍：资质是租户级共享数据（不是某个项目私有），所以独立成表而不是塞进项目 JSON；
有效期用 DATE 存储，便于规则层判断"已过期"，避免模型把过期证书判成满足。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, client_ip, get_current_user, get_db
from app.core.bid.check import is_expired
from app.core.bid.constants import QUALIFICATION_LABELS
from app.db.models import Qualification, new_id
from app.schemas.bid import QualificationCreate, QualificationOut, QualificationUpdate
from app.services.audit import record_audit

router = APIRouter(prefix="/qualifications", tags=["资质库"])


def _out(row: Qualification) -> QualificationOut:
    return QualificationOut.model_validate(row).model_copy(
        update={
            "category_label": QUALIFICATION_LABELS.get(row.category, "其他"),
            "expired": is_expired(row.valid_until),
        }
    )


@router.get("", response_model=list[QualificationOut])
async def list_qualifications(
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[QualificationOut]:
    rows = (
        await db.execute(
            select(Qualification)
            .where(Qualification.tenant_id == user.tenant_id)
            .order_by(Qualification.created_at.desc())
            .limit(200)
        )
    ).scalars()
    return [_out(row) for row in rows]


@router.post("", response_model=QualificationOut, status_code=status.HTTP_201_CREATED)
async def create_qualification(
    payload: QualificationCreate,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> QualificationOut:
    row = Qualification(
        id=new_id(),
        tenant_id=user.tenant_id,
        category=payload.category,
        name=payload.name.strip(),
        issuer=payload.issuer.strip(),
        cert_no=payload.cert_no.strip(),
        level=payload.level.strip(),
        holder=payload.holder.strip(),
        valid_until=payload.valid_until,
        notes=payload.notes.strip(),
    )
    db.add(row)
    await record_audit(
        db,
        action="qualification.create",
        tenant_id=user.tenant_id,
        user_id=user.id,
        resource_type="qualification",
        resource_id=row.id,
        ip=client_ip(request),
        detail={"name": row.name, "category": row.category},
    )
    await db.commit()
    await db.refresh(row)
    return _out(row)


@router.patch("/{qualification_id}", response_model=QualificationOut)
async def update_qualification(
    qualification_id: str,
    payload: QualificationUpdate,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> QualificationOut:
    row = await _get_owned(db, qualification_id, user.tenant_id)
    updates = payload.model_dump(exclude_unset=True)
    for field, value in updates.items():
        if isinstance(value, str):
            value = value.strip()
        setattr(row, field, value)
    await record_audit(
        db,
        action="qualification.update",
        tenant_id=user.tenant_id,
        user_id=user.id,
        resource_type="qualification",
        resource_id=row.id,
        ip=client_ip(request),
        detail={"fields": sorted(updates)},
    )
    await db.commit()
    await db.refresh(row)
    return _out(row)


@router.delete("/{qualification_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_qualification(
    qualification_id: str,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    row = await _get_owned(db, qualification_id, user.tenant_id)
    name = row.name
    await db.delete(row)
    await record_audit(
        db,
        action="qualification.delete",
        tenant_id=user.tenant_id,
        user_id=user.id,
        resource_type="qualification",
        resource_id=qualification_id,
        ip=client_ip(request),
        detail={"name": name},
    )
    await db.commit()


async def _get_owned(db: AsyncSession, qualification_id: str, tenant_id: str) -> Qualification:
    row = await db.scalar(
        select(Qualification).where(Qualification.id == qualification_id, Qualification.tenant_id == tenant_id)
    )
    if row is None:
        raise HTTPException(status_code=404, detail="资质不存在")
    return row


__all__ = ["router"]
