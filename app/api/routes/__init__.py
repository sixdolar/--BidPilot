from __future__ import annotations

from fastapi import APIRouter

from app.api.routes import admin, auth, bid, chat, documents, qualifications, sessions

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(sessions.router)
api_router.include_router(chat.router)
api_router.include_router(documents.router)
api_router.include_router(bid.router)
api_router.include_router(qualifications.router)
api_router.include_router(admin.router)

__all__ = ["api_router"]
