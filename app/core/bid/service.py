"""标书项目后台分析：抽取要求清单并落库，失败时把原因写回项目。

为什么放在后台任务里：
- 一份 80 页的招标文件要 10~40 秒才能抽完，同步请求会拖住连接、容易触发网关超时；
- 上传接口先返回 202 与项目 id，前端轮询详情即可看到"解析中 → 完成/失败"。
"""

from __future__ import annotations

import logging

from sqlalchemy import delete

from app.config import Settings
from app.core.bid.extract import BidExtractionError, extract_requirements
from app.db.models import BidProject, BidRequirement, utcnow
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
        project.status = "ready"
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


__all__ = ["analyze_project"]
