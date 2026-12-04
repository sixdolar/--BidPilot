"""对话接口：SSE 流式输出，LangGraph agent 自动调用工具。"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sse_starlette.sse import EventSourceResponse

from app.api.deps import (
    CurrentUser,
    get_current_user,
    get_db,
    get_embedder,
    get_settings_dep,
)
from app.api.routes.sessions import get_owned_session
from app.config import Settings
from app.core.agent.graph import build_agent_graph, chunk_text, usage_of
from app.core.agent.prompts import build_system_prompt
from app.core.agent.tools import build_tools
from app.core.rag.embeddings import Embedder
from app.db.models import ChatSession, Message, new_id, utcnow
from app.schemas.chat import ChatRequest

logger = logging.getLogger(__name__)
router = APIRouter(tags=["对话"])


def _sse(event: str, payload: dict[str, Any]) -> dict[str, str]:
    return {"event": event, "data": json.dumps(payload, ensure_ascii=False, default=str)}


def _history(messages: list[Message]) -> list[BaseMessage]:
    result: list[BaseMessage] = []
    for message in messages:
        if message.role == "user" and message.content:
            result.append(HumanMessage(content=message.content))
        elif message.role == "assistant" and message.content:
            result.append(AIMessage(content=message.content))
    return result


async def _save_assistant(
    request: Request,
    *,
    message_id: str,
    session_id: str,
    content: str,
    meta: dict[str, Any],
) -> None:
    """用独立会话落库，避免 SSE 生成器与请求事务互相影响。"""
    try:
        async with request.app.state.db.session() as session:
            session.add(Message(id=message_id, session_id=session_id, role="assistant", content=content, meta=meta))
            record = await session.get(ChatSession, session_id)
            if record is not None:
                record.updated_at = utcnow()
            await session.commit()
    except Exception:  # noqa: BLE001 - 落库失败不能影响已返回的流
        logger.exception("保存助手消息失败 session_id=%s", session_id)


@router.post("/chat")
async def chat(
    body: ChatRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings_dep),
    embedder: Embedder = Depends(get_embedder),
) -> EventSourceResponse:
    limiter = request.app.state.rate_limiter
    allowed, retry_after = await limiter.hit(f"chat:{user.id}")
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"请求过于频繁，请 {retry_after:.0f} 秒后再试",
            headers={"Retry-After": str(int(retry_after) + 1)},
        )
    request.app.state.metrics["chats"] += 1

    created = False
    if body.session_id:
        chat_session = await get_owned_session(db, body.session_id, user)
    else:
        title = body.message.strip().replace("\n", " ")[:30] or "新会话"
        chat_session = ChatSession(id=new_id(), tenant_id=user.tenant_id, user_id=user.id, title=title)
        db.add(chat_session)
        created = True

    user_message = Message(session_id=chat_session.id, role="user", content=body.message)
    db.add(user_message)
    chat_session.updated_at = utcnow()
    await db.commit()
    await db.refresh(chat_session)

    history_rows = (
        await db.execute(
            select(Message)
            .where(Message.session_id == chat_session.id)
            .order_by(Message.created_at.desc())
            .limit(settings.max_history_messages)
        )
    ).scalars()
    history = _history(list(reversed(list(history_rows))))

    tools = build_tools(db=db, settings=settings, tenant_id=user.tenant_id, embedder=embedder)
    system_prompt = build_system_prompt(
        tenant_name=user.tenant_name,
        user_name=user.display_name or user.email,
        tool_names=[tool.name for tool in tools],
    )
    graph = build_agent_graph(model=request.app.state.llm_factory(), tools=tools, system_prompt=system_prompt)
    assistant_id = new_id()
    started = time.perf_counter()
    recursion_limit = max(3, settings.agent_max_steps) * 2 + 1

    async def event_stream():
        yield _sse(
            "meta",
            {
                "session_id": chat_session.id,
                "user_message_id": user_message.id,
                "assistant_message_id": assistant_id,
                "created_session": created,
                "model": settings.llm_model,
            },
        )

        answer_chunks: list[str] = []
        final_text = ""
        tool_events: list[dict[str, Any]] = []
        usage: dict[str, int] = {}
        streamed_runs: set[str] = set()
        failed = False

        try:
            async for event in graph.astream_events(
                {"messages": history},
                config={"recursion_limit": recursion_limit},
                version="v2",
            ):
                kind = event.get("event")
                if kind == "on_chat_model_stream":
                    run_id = str(event.get("run_id", ""))
                    text = chunk_text(event["data"].get("chunk"))
                    if text:
                        streamed_runs.add(run_id)
                        answer_chunks.append(text)
                        yield _sse("token", {"text": text})
                elif kind == "on_chat_model_end":
                    run_id = str(event.get("run_id", ""))
                    message = event["data"].get("output")
                    if hasattr(message, "generations"):  # 兼容 LLMResult
                        try:
                            message = message.generations[0][0].message
                        except (AttributeError, IndexError):
                            message = None
                    if message is None:
                        continue
                    if not getattr(message, "tool_calls", None) and chunk_text(message):
                        final_text = chunk_text(message)
                    if run_id not in streamed_runs and chunk_text(message):
                        text = chunk_text(message)
                        answer_chunks.append(text)
                        yield _sse("token", {"text": text})
                    for key, value in usage_of(message).items():
                        usage[key] = usage.get(key, 0) + value
                elif kind == "on_tool_start":
                    tool_events.append({"name": event.get("name", ""), "input": event["data"].get("input")})
                    yield _sse(
                        "tool_start",
                        {"name": event.get("name", ""), "input": _short(event["data"].get("input"))},
                    )
                elif kind == "on_tool_end":
                    output = event["data"].get("output")
                    preview = _short(getattr(output, "content", output))
                    if tool_events:
                        tool_events[-1]["output"] = preview
                    yield _sse("tool_end", {"name": event.get("name", ""), "preview": preview})
        except Exception as exc:  # noqa: BLE001
            failed = True
            logger.exception("Agent 执行失败 session_id=%s", chat_session.id)
            yield _sse("error", {"message": f"生成失败：{exc}"})
        finally:
            content = final_text or "".join(answer_chunks)
            if not content and failed:
                content = "（本次生成失败，请稍后重试）"
            meta = {
                "model": settings.llm_model,
                "usage": usage,
                "tools": tool_events,
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "failed": failed,
            }
            task = asyncio.create_task(
                _save_assistant(
                    request,
                    message_id=assistant_id,
                    session_id=chat_session.id,
                    content=content,
                    meta=meta,
                )
            )
            request.app.state.background_tasks.add(task)
            task.add_done_callback(request.app.state.background_tasks.discard)
            request.app.state.metrics["tokens"] += usage.get("total_tokens", 0) or (
                usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
            )

        if not failed:
            yield _sse(
                "done",
                {
                    "session_id": chat_session.id,
                    "message_id": assistant_id,
                    "content": final_text or "".join(answer_chunks),
                    "usage": usage,
                    "tools": [item["name"] for item in tool_events],
                },
            )

    return EventSourceResponse(event_stream(), ping=15000, headers={"Cache-Control": "no-cache"})


def _short(value: Any, limit: int = 400) -> Any:
    if isinstance(value, str):
        return value[:limit]
    if isinstance(value, dict):
        return {key: _short(item, limit) for key, item in list(value.items())[:8]}
    return str(value)[:limit]
