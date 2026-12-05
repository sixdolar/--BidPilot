"""标书项目后台分析：抽取要求清单、资质自查、应答草稿，失败时把原因写回项目。

为什么放在后台任务里：
- 一份 80 页的招标文件要 10~40 秒才能抽完，同步请求会拖住连接、容易触发网关超时；
- 上传接口先返回 202 与项目 id，前端轮询详情即可看到"解析中 → 完成/失败"。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import attributes

from app.config import Settings
from app.core.bid.check import check_requirements, generate_draft
from app.core.bid.constants import (
    CATEGORY_LABELS,
    MAX_DRAFT_ITEMS,
    QUALIFICATION_LABELS,
)
from app.core.bid.extract import BidExtractionError, extract_requirements
from app.core.bid.rules import extract_rules
from app.core.rag.embeddings import Embedder
from app.core.rag.store import Hit, search_chunks
from app.db.models import BidCheck, BidProject, BidRequirement, BidRule, Qualification, utcnow
from app.db.session import Database
from app.services.audit import record_audit

logger = logging.getLogger(__name__)


async def analyze_project(
    *,
    db: Database,
    settings: Settings,
    project_id: str,
    user_id: str,
    ip: str,
    text: str,
) -> None:
    """后台任务入口：自己开数据库会话，绝不使用请求生命周期里的会话。"""
    try:
        summary, requirements = await extract_requirements(settings, text)
    except BidExtractionError as exc:
        logger.warning("标书解析失败 project_id=%s：%s", project_id, exc)
        await _mark_failed(db, project_id, user_id=user_id, ip=ip, message=str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - 后台任务不能把异常抛给事件循环
        logger.exception("标书解析出现未预期异常 project_id=%s", project_id)
        await _mark_failed(db, project_id, user_id=user_id, ip=ip, message=f"解析失败：{exc}")
        return

    async with db.session() as session:
        project = await session.get(BidProject, project_id)
        if project is None:
            logger.warning("标书项目已被删除，跳过落库 project_id=%s", project_id)
            return
        await session.execute(delete(BidRequirement).where(BidRequirement.project_id == project_id))
        session.add_all([BidRequirement(project_id=project_id, **item) for item in requirements])
        project.summary = summary
        project.error = ""
        project.updated_at = utcnow()
        await record_audit(
            session,
            action="bid.project_analyze",
            tenant_id=project.tenant_id,
            user_id=user_id,
            resource_type="bid_project",
            resource_id=project_id,
            ip=ip,
            detail={"requirements": len(requirements), "truncated": summary.get("truncated", False)},
        )
        await session.commit()

    # 规则抽取完成后再置 ready：前端看到"已解析"时，要求清单与合规规则都已就绪，
    # 避免轮询方拿到 ready 却读到 0 条规则（测试里就因此偶发失败过）。
    await _extract_rules_for(db, settings, project_id, user_id=user_id, ip=ip)

    async with db.session() as session:
        project = await session.get(BidProject, project_id)
        if project is None or project.status != "extracting":
            return
        project.status = "ready"
        project.updated_at = utcnow()
        await session.commit()


async def _extract_rules_for(db: Database, settings: Settings, project_id: str, *, user_id: str, ip: str) -> None:
    """解析完成后补一步规则抽取；失败只记录在 summary，不影响要求清单可用。"""
    try:
        async with db.session() as session:
            rows = (
                await session.execute(
                    select(BidRequirement)
                    .where(BidRequirement.project_id == project_id)
                    .order_by(BidRequirement.ordinal)
                )
            ).scalars()
            items = [_requirement_dict(row) for row in rows]
        rules = await extract_rules(settings, items)
        async with db.session() as session:
            project = await session.get(BidProject, project_id)
            if project is None:
                return
            await session.execute(delete(BidRule).where(BidRule.project_id == project_id))
            session.add_all([BidRule(project_id=project_id, **rule) for rule in rules])
            set_state(project, "rules", {"state": "done", "count": len(rules)})
            project.updated_at = utcnow()
            await record_audit(
                session,
                action="bid.project_rules",
                tenant_id=project.tenant_id,
                user_id=user_id,
                resource_type="bid_project",
                resource_id=project_id,
                ip=ip,
                detail={"count": len(rules)},
            )
            await session.commit()
        logger.info("合规规则抽取完成 project_id=%s count=%s", project_id, len(rules))
    except Exception as exc:  # noqa: BLE001 - 规则抽取失败不应让解析任务整体失败
        logger.warning("合规规则抽取失败 project_id=%s：%s", project_id, exc)
        async with db.session() as session:
            project = await session.get(BidProject, project_id)
            if project is None:
                return
            set_state(project, "rules", {"state": "failed", "error": str(exc)[:300]})
            project.updated_at = utcnow()
            await session.commit()


async def _mark_failed(db: Database, project_id: str, *, user_id: str, ip: str, message: str) -> None:
    async with db.session() as session:
        project = await session.get(BidProject, project_id)
        if project is None:
            return
        project.status = "failed"
        project.error = message[:1000]
        project.updated_at = utcnow()
        await record_audit(
            session,
            action="bid.project_analyze",
            tenant_id=project.tenant_id,
            user_id=user_id,
            resource_type="bid_project",
            resource_id=project_id,
            status="error",
            ip=ip,
            detail={"error": message[:300]},
        )
        await session.commit()


def _requirement_dict(row: BidRequirement) -> dict[str, Any]:
    return {
        "id": row.id,
        "category": row.category,
        "category_label": CATEGORY_LABELS.get(row.category, row.category),
        "title": row.title,
        "detail": row.detail,
        "mandatory": row.mandatory,
        "section": row.section,
        "score": row.score,
    }


def _qualification_dict(row: Qualification) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "category": row.category,
        "category_label": QUALIFICATION_LABELS.get(row.category, row.category),
        "issuer": row.issuer,
        "cert_no": row.cert_no,
        "level": row.level,
        "holder": row.holder,
        "valid_until": row.valid_until.isoformat() if row.valid_until else "",
        "notes": row.notes,
    }


def set_state(project: BidProject, key: str, value: dict[str, Any]) -> None:
    """改写 JSON 列后显式标记脏字段，否则 SQLAlchemy 不会生成 UPDATE。"""
    summary = dict(project.summary or {})
    summary[key] = value
    project.summary = summary
    attributes.flag_modified(project, "summary")


async def run_checks(
    *,
    db: Database,
    settings: Settings,
    project_id: str,
    user_id: str,
    ip: str,
) -> None:
    """后台任务：资质自查。先读数据、再调模型、最后短事务落库，避免长时间占用连接。"""
    try:
        async with db.session() as session:
            project = await session.get(BidProject, project_id)
            if project is None:
                return
            rows = (
                await session.execute(
                    select(BidRequirement)
                    .where(BidRequirement.project_id == project_id)
                    .order_by(BidRequirement.ordinal)
                )
            ).scalars()
            requirements = [_requirement_dict(row) for row in rows]
            quals = (
                await session.execute(select(Qualification).where(Qualification.tenant_id == project.tenant_id))
            ).scalars()
            qualifications = [_qualification_dict(row) for row in quals]
        if not requirements:
            raise BidExtractionError("项目还没有要求条目，请先等待解析完成")

        results = await check_requirements(settings, requirements, qualifications)
        counts = {
            status: sum(1 for item in results.values() if item["status"] == status)
            for status in ("satisfied", "missing", "uncertain", "manual")
        }
        counts["total"] = len(requirements)

        async with db.session() as session:
            project = await session.get(BidProject, project_id)
            if project is None:
                return
            await session.execute(delete(BidCheck).where(BidCheck.project_id == project_id))
            session.add_all(
                [
                    BidCheck(
                        project_id=project_id,
                        requirement_id=row["id"],
                        status=results[row["id"]]["status"],
                        reason=results[row["id"]]["reason"],
                        matched_name=results[row["id"]]["matched_name"],
                        confidence=results[row["id"]].get("confidence"),
                    )
                    for row in requirements
                ]
            )
            set_state(
                project,
                "check",
                {
                    "state": "done",
                    "at": utcnow().isoformat(),
                    "counts": counts,
                    "with_model": settings.llm_configured,
                },
            )
            project.updated_at = utcnow()
            await record_audit(
                session,
                action="bid.project_check",
                tenant_id=project.tenant_id,
                user_id=user_id,
                resource_type="bid_project",
                resource_id=project_id,
                ip=ip,
                detail={"counts": counts, "with_model": settings.llm_configured},
            )
            await session.commit()
        logger.info("资质自查完成 project_id=%s counts=%s", project_id, counts)
    except Exception as exc:  # noqa: BLE001 - 后台任务不能把异常抛给事件循环
        logger.exception("资质自查失败 project_id=%s", project_id)
        await _mark_state_failed(db, project_id, key="check", message=str(exc))


async def run_drafts(
    *,
    db: Database,
    settings: Settings,
    embedder: Embedder,
    project_id: str,
    user_id: str,
    ip: str,
) -> None:
    """后台任务：为评分项/资格条件逐条生成应答草稿（带知识库引用编号）。"""
    try:
        async with db.session() as session:
            project = await session.get(BidProject, project_id)
            if project is None:
                return
            tenant_id = project.tenant_id
            rows = (
                await session.execute(
                    select(BidRequirement)
                    .where(BidRequirement.project_id == project_id)
                    .order_by(BidRequirement.ordinal)
                )
            ).scalars()
            requirements = [_requirement_dict(row) for row in rows]
        targets = [row for row in requirements if row["category"] in {"scoring", "qualification"}]
        targets = targets[:MAX_DRAFT_ITEMS]
        if not targets:
            raise BidExtractionError("没有可生成草稿的评分项或资格条件")

        generated = 0
        failed = 0
        for row in targets:
            async with db.session() as session:
                check = await session.scalar(select(BidCheck).where(BidCheck.requirement_id == row["id"]))
                matched_name = check.matched_name if check else ""
                query = f"{row['title']} {str(row['detail'])[:200]}"
                try:
                    hits: list[Hit] = await search_chunks(session, embedder, tenant_id=tenant_id, query=query, top_k=3)
                except Exception:  # noqa: BLE001 - 检索失败不应阻断草稿生成
                    logger.warning("草稿检索失败 requirement_id=%s", row["id"])
                    hits = []
            try:
                draft = await generate_draft(settings, row, hits, matched_name)
            except BidExtractionError as exc:
                logger.warning("草稿生成失败 requirement_id=%s：%s", row["id"], exc)
                failed += 1
                continue
            async with db.session() as session:
                check = await session.scalar(select(BidCheck).where(BidCheck.requirement_id == row["id"]))
                if check is None:
                    check = BidCheck(
                        project_id=project_id,
                        requirement_id=row["id"],
                        status="pending",
                        matched_name=matched_name,
                    )
                    session.add(check)
                check.draft = draft
                await session.commit()
            generated += 1

        async with db.session() as session:
            project = await session.get(BidProject, project_id)
            if project is None:
                return
            set_state(
                project,
                "draft",
                {
                    "state": "done",
                    "at": utcnow().isoformat(),
                    "count": generated,
                    "failed": failed,
                },
            )
            project.updated_at = utcnow()
            await record_audit(
                session,
                action="bid.project_draft",
                tenant_id=project.tenant_id,
                user_id=user_id,
                resource_type="bid_project",
                resource_id=project_id,
                ip=ip,
                detail={"generated": generated, "failed": failed},
            )
            await session.commit()
        logger.info("应答草稿完成 project_id=%s generated=%s failed=%s", project_id, generated, failed)
    except Exception as exc:  # noqa: BLE001
        logger.exception("应答草稿失败 project_id=%s", project_id)
        await _mark_state_failed(db, project_id, key="draft", message=str(exc))


async def _mark_state_failed(db: Database, project_id: str, *, key: str, message: str) -> None:
    async with db.session() as session:
        project = await session.get(BidProject, project_id)
        if project is None:
            return
        set_state(
            project,
            key,
            {"state": "failed", "at": utcnow().isoformat(), "error": message[:500]},
        )
        project.updated_at = utcnow()
        await session.commit()


__all__ = ["analyze_project", "run_checks", "run_drafts"]
