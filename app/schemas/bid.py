"""标书助手的请求 / 响应模型。"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common import UtcDatetime

Category = Literal["qualification", "scoring", "disqualification", "format", "other"]


class BidRequirementOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    category: Category
    category_label: str = ""
    title: str
    detail: str
    mandatory: bool
    section: str
    page: int | None = None
    score: float | None = None


class BidProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    filename: str
    size_bytes: int
    status: Literal["extracting", "ready", "failed"]
    error: str
    summary: dict[str, Any] = Field(default_factory=dict)
    created_at: UtcDatetime
    updated_at: UtcDatetime


class BidProjectDetail(BidProjectOut):
    requirements: list[BidRequirementOut] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)


class BidProjectCreateResponse(BidProjectOut):
    """上传成功后的即时响应：解析在后台进行，前端轮询详情。"""

    message: str = "文件已接收，正在后台抽取要求清单"
