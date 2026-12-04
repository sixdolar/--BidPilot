"""标书助手接口：上传招标文件、后台抽取要求清单、查看与删除项目。"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, client_ip, get_current_user, get_db, get_settings_dep
from app.config import Settings
from app.core.bid import service
from app.core.bid.constants import CATEGORY_LABELS
from app.core.bid.extract import BidFileError, extract_text
from app.db.models import BidProject, BidRequirement, new_id
from app.schemas.bid import (
    BidProjectCreateResponse,
    BidProjectDetail,
    BidProjectOut,
    BidRequirementOut,
)
from app.services.audit import record_audit

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/bid", tags=["标书助手"])


def _requirement_out(row: BidRequirement) -> BidRequirementOut:
    return BidRequirementOut.model_validate(row).model_copy(
        update={"category_label": CATEGORY_LABELS.get(row.category, "其他要求")}
    )


@router.post("/projects", response_model=BidProjectCreateResponse, status_code=status.HTTP_202_ACCEPTED)
async def create_project(
    request: Request,
    file: UploadFile = File(...),
    name: str = Form(default=""),
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> BidProjectCreateResponse:
    max_bytes = settings.bid_max_upload_mb * 1024 * 1024
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"文件超过 {settings.bid_max_upload_mb} MB 限制",
        )

    filename = file.filename or "tender.txt"
    try:
        text = await asyncio.to_thread(extract_text, filename, data)
    except BidFileError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    project = BidProject(
        id=new_id(),
        tenant_id=user.tenant_id,
        user_id=user.id,
        name=name.strip()[:200] or Path(filename).stem[:200],
        filename=filename[:255],
        size_bytes=len(data),
        status="extracting",
    )
    db.add(project)

    target_dir = settings.bid_dir / user.tenant_id
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / f"{project.id}{Path(filename).suffix.lower()}"
    await asyncio.to_thread(target.write_bytes, data)

    await record_audit(
        db,
        action="bid.project_create",
        tenant_id=user.tenant_id,
        user_id=user.id,
        resource_type="bid_project",
        resource_id=project.id,
        ip=client_ip(request),
        detail={"name": project.name, "filename": filename, "size": project.size_bytes},
    )
    await db.commit()
    await db.refresh(project)

    task = asyncio.create_task(
        service.analyze_project(
            db=request.app.state.db,
            settings=settings,
            project_id=project.id,
            user_id=user.id,
            ip=client_ip(request),
            text=text,
        )
    )
    request.app.state.background_tasks.add(task)
    task.add_done_callback(request.app.state.background_tasks.discard)

    logger.info("标书项目已创建 project_id=%s tenant=%s chars=%s", project.id, user.tenant_id, len(text))
    return BidProjectCreateResponse.model_validate(project)


@router.get("/projects", response_model=list[BidProjectOut])
async def list_projects(
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[BidProjectOut]:
    rows = (
        await db.execute(
            select(BidProject)
            .where(BidProject.tenant_id == user.tenant_id)
            .order_by(BidProject.created_at.desc())
            .limit(100)
        )
    ).scalars()
    return [BidProjectOut.model_validate(row) for row in rows]


@router.get("/projects/{project_id}", response_model=BidProjectDetail)
async def get_project(
    project_id: str,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BidProjectDetail:
    project = await db.scalar(
        select(BidProject).where(BidProject.id == project_id, BidProject.tenant_id == user.tenant_id)
    )
    if project is None:
        raise HTTPException(status_code=404, detail="标书项目不存在")
    rows = (
        await db.execute(
            select(BidRequirement).where(BidRequirement.project_id == project_id).order_by(BidRequirement.ordinal)
        )
    ).scalars()
    summary = dict(project.summary or {})
    return BidProjectDetail(
        **BidProjectOut.model_validate(project).model_dump(),
        requirements=[_requirement_out(row) for row in rows],
        counts=summary.get("counts") or {},
    )


@router.delete("/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: str,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> None:
    project = await db.scalar(
        select(BidProject).where(BidProject.id == project_id, BidProject.tenant_id == user.tenant_id)
    )
    if project is None:
        raise HTTPException(status_code=404, detail="标书项目不存在")
    for path in (settings.bid_dir / user.tenant_id).glob(f"{project_id}.*"):
        try:
            await asyncio.to_thread(path.unlink)
        except OSError:  # 文件删不掉不应阻塞业务数据清理
            logger.warning("删除标书原件失败：%s", path)
    name = project.name
    await db.delete(project)
    await record_audit(
        db,
        action="bid.project_delete",
        tenant_id=user.tenant_id,
        user_id=user.id,
        resource_type="bid_project",
        resource_id=project_id,
        ip=client_ip(request),
        detail={"name": name},
    )
    await db.commit()


__all__ = ["router"]
