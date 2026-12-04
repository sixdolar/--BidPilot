from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import UtcDatetime


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str | None
    action: str
    resource_type: str
    resource_id: str
    status: str
    detail: dict[str, Any] = Field(default_factory=dict)
    ip: str
    created_at: UtcDatetime


class StatsOut(BaseModel):
    users: int
    sessions: int
    messages: int
    documents: int


class AdminPasswordReset(BaseModel):
    new_password: str = Field(min_length=8, max_length=128)
