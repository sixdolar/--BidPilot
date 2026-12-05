"""健康检查与基础指标（无需认证，供网关 / K8s 探针使用）。"""

from __future__ import annotations

import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app import __version__

router = APIRouter(tags=["运维"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@router.get("/readyz")
async def readyz(request: Request) -> JSONResponse:
    checks: dict[str, str] = {}
    healthy = True
    try:
        await request.app.state.db.ping()
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["database"] = f"error: {exc}"
        healthy = False
    limiter = getattr(request.app.state, "rate_limiter", None)
    backend = getattr(limiter, "backend", "memory")
    checks["rate_limiter"] = backend
    if getattr(limiter, "_degraded", False):
        # Redis 掉了但请求仍可服务：标记降级而不是摘流量
        checks["rate_limiter"] = f"{backend} (degraded)"
    if not healthy:
        return JSONResponse(status_code=503, content={"status": "unavailable", "checks": checks})
    return JSONResponse(status_code=200, content={"status": "ready", "checks": checks})


@router.get("/metrics", response_class=PlainTextResponse)
async def metrics(request: Request) -> str:
    data = request.app.state.metrics
    uptime = time.time() - data["started_at"]
    lines = [
        "# HELP agent_uptime_seconds 进程运行时长",
        "# TYPE agent_uptime_seconds gauge",
        f"agent_uptime_seconds {uptime:.1f}",
        "# HELP agent_requests_total HTTP 请求总数",
        "# TYPE agent_requests_total counter",
        f"agent_requests_total {data['requests']}",
        "# HELP agent_errors_total 服务端错误总数",
        "# TYPE agent_errors_total counter",
        f"agent_errors_total {data['errors']}",
        "# HELP agent_chat_requests_total 对话请求总数",
        "# TYPE agent_chat_requests_total counter",
        f"agent_chat_requests_total {data['chats']}",
        "# HELP agent_tokens_total 模型 token 消耗总量",
        "# TYPE agent_tokens_total counter",
        f"agent_tokens_total {data['tokens']}",
    ]
    return "\n".join(lines) + "\n"
