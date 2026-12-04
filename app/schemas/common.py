"""通用响应类型与时间序列化。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Generic, TypeVar

from pydantic import BaseModel, PlainSerializer

T = TypeVar("T")


def to_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


UtcDatetime = Annotated[
    datetime,
    PlainSerializer(
        lambda value: to_utc(value).isoformat(timespec="seconds").replace("+00:00", "Z"),
        return_type=str,
    ),
]


class ErrorInfo(BaseModel):
    code: str
    message: str
    request_id: str = ""


class ErrorResponse(BaseModel):
    error: ErrorInfo


class Item(BaseModel, Generic[T]):
    data: T


class Items(BaseModel, Generic[T]):
    data: list[T]
    total: int
