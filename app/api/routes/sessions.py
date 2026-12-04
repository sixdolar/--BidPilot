"""会话管理：列表、创建、改名、删除、读取消息。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, get_current_user, get_db
from app.db.models import ChatSession, Message, utcnow
from app.schemas.chat import MessageOut, SessionCreate, SessionOut, SessionUpdate

router = APIRouter(prefix="/sessions", tags=["会话"])


async def get_owned_session(db: AsyncSession, session_id: str, user: CurrentUser) -> ChatSession:
    session = await db.scalar(
        select(ChatSession).where(
            ChatSession.id == session_id,
            ChatSession.tenant_id == user.tenant_id,
            ChatSession.user_id == user.id,
        )
    )
    if session is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="会话不存在")
    return session


@router.get("", response_model=list[SessionOut])
async def list_sessions(
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[SessionOut]:
    counts = (
        select(func.count(Message.id))
        .where(Message.session_id == ChatSession.id)
        .correlate(ChatSession)
        .scalar_subquery()
    )
    rows = (
        await db.execute(
            select(ChatSession, counts.label("message_count"))
            .where(ChatSession.tenant_id == user.tenant_id, ChatSession.user_id == user.id)
            .order_by(ChatSession.updated_at.desc())
            .limit(100)
        )
    ).all()
    result: list[SessionOut] = []
    for session, message_count in rows:
        item = SessionOut.model_validate(session)
        item.message_count = int(message_count or 0)
        result.append(item)
    return result


@router.post("", response_model=SessionOut, status_code=status.HTTP_201_CREATED)
async def create_session(
    body: SessionCreate,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SessionOut:
    session = ChatSession(tenant_id=user.tenant_id, user_id=user.id, title=body.title.strip() or "新会话")
    db.add(session)
    await db.commit()
    await db.refresh(session)
    return SessionOut.model_validate(session)


@router.get("/{session_id}/messages", response_model=list[MessageOut])
async def list_messages(
    session_id: str,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[MessageOut]:
    await get_owned_session(db, session_id, user)
    rows = (
        await db.execute(
            select(Message).where(Message.session_id == session_id).order_by(Message.created_at.asc()).limit(500)
        )
    ).scalars()
    return [MessageOut.model_validate(message) for message in rows]


@router.patch("/{session_id}", response_model=SessionOut)
async def rename_session(
    session_id: str,
    body: SessionUpdate,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> SessionOut:
    session = await get_owned_session(db, session_id, user)
    session.title = body.title.strip()
    session.updated_at = utcnow()
    await db.commit()
    await db.refresh(session)
    return SessionOut.model_validate(session)


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(
    session_id: str,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    session = await get_owned_session(db, session_id, user)
    await db.delete(session)
    await db.commit()
