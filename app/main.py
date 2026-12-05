"""FastAPI 应用入口：中间件、异常处理、路由装配、生命周期。"""

from __future__ import annotations

import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app import __version__
from app.api.routes import api_router
from app.api.routes.health import router as health_router
from app.config import Settings, get_settings
from app.core.agent.llm import build_chat_model
from app.core.rag.embeddings import Embedder
from app.db.init_db import init_database
from app.db.session import Database
from app.logging_setup import request_id_var, setup_logging
from app.services.ratelimit import build_rate_limiter

logger = logging.getLogger("app")


def create_app(settings: Settings | None = None, database: Database | None = None) -> FastAPI:
    settings = settings or get_settings()
    settings.normalize()
    settings.ensure_dirs()
    setup_logging(settings.debug)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        owned = database is None
        db = database or Database(
            settings.database_url,
            echo=settings.debug,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
        )
        app.state.db = db
        limiter = build_rate_limiter(settings)
        app.state.rate_limiter = limiter
        try:
            await init_database(db, settings)
            logger.info(
                "服务启动完成：%s (%s) db=%s limiter=%s",
                settings.app_name,
                settings.environment,
                settings.database_backend,
                getattr(limiter, "backend", "unknown"),
            )
            yield
        finally:
            await limiter.aclose()
            if owned:
                await db.dispose()
            app.state.db = None

    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        description="投标应答助手：解析招标文件、抽取要求清单、评估废标风险；多租户、RBAC、RAG 与审计。",
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url=None,
    )

    app.state.settings = settings
    app.state.embedder = Embedder(settings)
    app.state.llm_factory = lambda: build_chat_model(settings)
    app.state.rate_limiter = None  # lifespan 里按配置创建，测试可直接替换
    app.state.background_tasks = set()
    app.state.metrics = {
        "started_at": time.time(),
        "requests": 0,
        "errors": 0,
        "chats": 0,
        "tokens": 0,
    }

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        token = request_id_var.set(request_id)
        started = time.perf_counter()
        metrics: dict[str, Any] = app.state.metrics
        metrics["requests"] += 1
        try:
            response = await call_next(request)
        except Exception:
            metrics["errors"] += 1
            raise
        finally:
            elapsed_ms = (time.perf_counter() - started) * 1000
            logger.info(
                "request",
                extra={
                    "extra_fields": {
                        "method": request.method,
                        "path": request.url.path,
                        "elapsed_ms": round(elapsed_ms, 1),
                    }
                },
            )
            request_id_var.reset(token)

        response.headers["X-Request-ID"] = request_id
        response.headers["X-Process-Time-Ms"] = f"{elapsed_ms:.1f}"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        if response.status_code >= 500:
            metrics["errors"] += 1
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials="*" not in settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
        expose_headers=["X-Request-ID", "X-Process-Time-Ms"],
        max_age=600,
    )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        message = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": f"HTTP_{exc.status_code}",
                    "message": message,
                    "request_id": request_id_var.get(),
                }
            },
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        first = errors[0] if errors else {}
        location = ".".join(str(part) for part in first.get("loc", []) if part != "body")
        detail = f"{location}: {first.get('msg', '参数不合法')}".strip(": ")
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": f"参数校验失败（{detail}）",
                    "request_id": request_id_var.get(),
                }
            },
        )

    app.include_router(health_router)
    app.include_router(api_router, prefix=settings.api_prefix)

    static_dir = Path(__file__).resolve().parent / "static"
    if static_dir.is_dir():
        app.mount("/console", StaticFiles(directory=static_dir, html=True), name="console")

    @app.get("/", include_in_schema=False)
    async def index() -> dict[str, str]:
        return {
            "service": settings.app_name,
            "version": __version__,
            "docs": "/docs",
            "console": "/console/",
            "api": settings.api_prefix,
            "health": "/healthz",
        }

    return app


app = create_app()
