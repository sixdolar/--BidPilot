"""标书助手接口：上传招标文件、后台抽取要求清单、资质自查、生成应答草稿。"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import attributes

from app.api.deps import CurrentUser, client_ip, get_current_user, get_db, get_settings_dep
from app.config import Settings
from app.core.bid import service
from app.core.bid.check import status_label
from app.core.bid.constants import CATEGORY_LABELS, RULE_KINDS
from app.core.bid.export import DOCX_MIME, build_tender_docx
from app.core.bid.extract import BidFileError, extract_text
from app.core.bid.rules import clean_facts, compliance_counts, evaluate_rules
from app.db.models import BidCheck, BidProject, BidRequirement, BidRule, Tenant, new_id, utcnow
from app.schemas.bid import (
    BidComplianceOut,
    BidFactsIn,
    BidProjectCreateResponse,
    BidProjectDetail,
    BidProjectOut,
    BidRequirementOut,
    BidRuleOut,
    BidTaskResponse,
)
from app.services.audit import record_audit

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/bid", tags=["标书助手"])


def _requirement_out(row: BidRequirement, check: BidCheck | None) -> BidRequirementOut:
    base = BidRequirementOut.model_validate(row)
    return base.model_copy(
        update={
            "category_label": CATEGORY_LABELS.get(row.category, "其他要求"),
            "status": check.status if check else "pending",
            "status_label": status_label(check.status) if check else "待自查",
            "reason": check.reason if check else "",
            "matched_name": check.matched_name if check else "",
            "draft": check.draft if check else "",
        }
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
    check_rows = (await db.execute(select(BidCheck).where(BidCheck.project_id == project_id))).scalars()
    checks = {row.requirement_id: row for row in check_rows}
    summary = dict(project.summary or {})
    return BidProjectDetail(
        **BidProjectOut.model_validate(project).model_dump(),
        requirements=[_requirement_out(row, checks.get(row.id)) for row in rows],
        counts=summary.get("counts") or {},
        check=summary.get("check") or {},
        draft=summary.get("draft") or {},
    )


@router.post(
    "/projects/{project_id}/check",
    response_model=BidTaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_check(
    project_id: str,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> BidTaskResponse:
    """资质自查：规则匹配打底，配置了模型时再让模型复核灰区。"""
    project = await _get_owned_project(db, project_id, user.tenant_id)
    if project.status != "ready":
        raise HTTPException(status_code=409, detail="要求清单尚未解析完成，请稍候再自查")
    service.set_state(project, "check", {"state": "checking", "at": utcnow().isoformat()})
    project.updated_at = utcnow()
    await db.commit()

    task = asyncio.create_task(
        service.run_checks(
            db=request.app.state.db,
            settings=settings,
            project_id=project_id,
            user_id=user.id,
            ip=client_ip(request),
        )
    )
    request.app.state.background_tasks.add(task)
    task.add_done_callback(request.app.state.background_tasks.discard)
    return BidTaskResponse(state="checking", message="正在对照资质库自查，通常需要几秒到半分钟")


@router.post(
    "/projects/{project_id}/drafts",
    response_model=BidTaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_drafts(
    project_id: str,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
) -> BidTaskResponse:
    """逐条生成应答草稿：以知识库检索结果为依据，并标注引用编号。"""
    project = await _get_owned_project(db, project_id, user.tenant_id)
    if project.status != "ready":
        raise HTTPException(status_code=409, detail="要求清单尚未解析完成，请稍候再生成草稿")
    service.set_state(project, "draft", {"state": "drafting", "at": utcnow().isoformat()})
    project.updated_at = utcnow()
    await db.commit()

    task = asyncio.create_task(
        service.run_drafts(
            db=request.app.state.db,
            settings=settings,
            embedder=request.app.state.embedder,
            project_id=project_id,
            user_id=user.id,
            ip=client_ip(request),
        )
    )
    request.app.state.background_tasks.add(task)
    task.add_done_callback(request.app.state.background_tasks.discard)
    return BidTaskResponse(state="drafting", message="正在生成应答草稿，每条约需几秒")


@router.get("/projects/{project_id}/rules", response_model=list[BidRuleOut])
async def list_rules(
    project_id: str,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[BidRuleOut]:
    """项目解析完成后由模型抽出的数值规则，供界面解释"合规自检为什么这样判"。"""
    await _get_owned_project(db, project_id, user.tenant_id)
    rules = await _load_rules(db, project_id)
    return [BidRuleOut(**rule) for rule in rules]


@router.get("/projects/{project_id}/compliance", response_model=BidComplianceOut)
async def get_compliance(
    project_id: str,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BidComplianceOut:
    project = await _get_owned_project(db, project_id, user.tenant_id)
    return await _compliance_payload(db, project)


@router.put("/projects/{project_id}/facts", response_model=BidComplianceOut)
async def save_facts(
    project_id: str,
    payload: BidFactsIn,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> BidComplianceOut:
    """保存投标信息并立即重算合规结论；判定全部在代码里完成，不调用模型。"""
    project = await _get_owned_project(db, project_id, user.tenant_id)
    if project.status != "ready":
        raise HTTPException(status_code=409, detail="要求清单尚未解析完成，请稍候再填写投标信息")
    facts = clean_facts(payload.model_dump())
    summary = dict(project.summary or {})
    summary["facts"] = facts
    project.summary = summary
    attributes.flag_modified(project, "summary")
    project.updated_at = utcnow()
    await record_audit(
        db,
        action="bid.project_facts",
        tenant_id=user.tenant_id,
        user_id=user.id,
        resource_type="bid_project",
        resource_id=project_id,
        ip=client_ip(request),
        detail={"facts": facts},
    )
    await db.commit()
    return await _compliance_payload(db, project)


async def _load_rules(db: AsyncSession, project_id: str) -> list[dict]:
    rows = await db.execute(
        select(BidRule, BidRequirement.title)
        .join(BidRequirement, BidRule.requirement_id == BidRequirement.id)
        .where(BidRule.project_id == project_id)
        .order_by(BidRequirement.ordinal)
    )
    return [
        {
            "id": rule.id,
            "requirement_id": rule.requirement_id,
            "requirement_title": title or "",
            "kind": rule.kind,
            "kind_label": RULE_KINDS.get(rule.kind, rule.kind),
            "operator": rule.operator,
            "value": rule.value,
            "unit": rule.unit,
            "quote": rule.quote,
        }
        for rule, title in rows
    ]


async def _compliance_payload(db: AsyncSession, project: BidProject) -> BidComplianceOut:
    rule_dicts = await _load_rules(db, project.id)
    facts = clean_facts((project.summary or {}).get("facts") or {})
    results = evaluate_rules(rule_dicts, facts)
    return BidComplianceOut(
        facts=facts,
        results=results,
        counts=compliance_counts(results),
        rules_count=len(rule_dicts),
    )


@router.get("/projects/{project_id}/export")
async def export_project(
    project_id: str,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """导出 Word 应答底稿：含自查结论、草稿、废标风险与待补充清单。"""
    project = await _get_owned_project(db, project_id, user.tenant_id)
    if project.status != "ready":
        raise HTTPException(status_code=409, detail="要求清单尚未解析完成，请稍候再导出")
    rows = list(
        (
            await db.execute(
                select(BidRequirement).where(BidRequirement.project_id == project_id).order_by(BidRequirement.ordinal)
            )
        ).scalars()
    )
    if not rows:
        raise HTTPException(status_code=409, detail="该项目还没有要求，无法导出")
    check_rows = (await db.execute(select(BidCheck).where(BidCheck.project_id == project_id))).scalars()
    checks = {row.requirement_id: row for row in check_rows}
    tenant_name = await db.scalar(select(Tenant.name).where(Tenant.id == user.tenant_id)) or "投标人"
    rule_dicts = await _load_rules(db, project_id)
    facts = clean_facts((project.summary or {}).get("facts") or {})
    compliance_results = evaluate_rules(rule_dicts, facts)
    compliance = {
        "facts": facts,
        "results": compliance_results,
        "counts": compliance_counts(compliance_results),
    }

    payload = await asyncio.to_thread(
        build_tender_docx,
        project=project,
        requirements=rows,
        checks=checks,
        tenant_name=tenant_name,
        generated_at=utcnow(),
        compliance=compliance,
    )
    await record_audit(
        db,
        action="bid.project_export",
        tenant_id=user.tenant_id,
        user_id=user.id,
        resource_type="bid_project",
        resource_id=project_id,
        ip=client_ip(request),
        detail={"requirements": len(rows), "bytes": len(payload)},
    )
    await db.commit()
    filename = quote(f"{project.name}-投标应答底稿.docx")
    return Response(
        content=payload,
        media_type=DOCX_MIME,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


async def _get_owned_project(db: AsyncSession, project_id: str, tenant_id: str) -> BidProject:
    project = await db.scalar(select(BidProject).where(BidProject.id == project_id, BidProject.tenant_id == tenant_id))
    if project is None:
        raise HTTPException(status_code=404, detail="标书项目不存在")
    return project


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
