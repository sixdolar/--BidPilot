"""标书助手与资质库的请求 / 响应模型。"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.common import UtcDatetime

Category = Literal["qualification", "scoring", "disqualification", "format", "other"]
QualificationCategory = Literal["certificate", "performance", "personnel", "financial", "other"]
CheckStatus = Literal["satisfied", "missing", "uncertain", "manual", "pending"]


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
    # 自查结果（未自查时为空默认值）
    status: CheckStatus = "pending"
    status_label: str = ""
    reason: str = ""
    matched_name: str = ""
    draft: str = ""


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
    check: dict[str, Any] = Field(default_factory=dict)
    draft: dict[str, Any] = Field(default_factory=dict)


class BidProjectCreateResponse(BidProjectOut):
    """上传成功后的即时响应：解析在后台进行，前端轮询详情。"""

    message: str = "文件已接收，正在后台抽取要求清单"


class BidTaskResponse(BaseModel):
    """后台任务的即时响应：前端据 state 轮询详情。"""

    state: Literal["checking", "drafting"]
    message: str


class BidFactsIn(BaseModel):
    """投标信息：报价与保证金按万元填写，其余按天/年填写，全部可选。"""

    price_wan: float | None = Field(default=None, ge=0, le=1_000_000)
    validity_days: int | None = Field(default=None, ge=0, le=3650)
    duration_days: int | None = Field(default=None, ge=0, le=3650)
    warranty_years: float | None = Field(default=None, ge=0, le=50)
    deposit_wan: float | None = Field(default=None, ge=0, le=100_000)


class BidRuleOut(BaseModel):
    id: str
    requirement_id: str
    requirement_title: str = ""
    kind: str
    kind_label: str
    operator: str
    value: float
    unit: str
    quote: str = ""


class ComplianceResultOut(BaseModel):
    id: str = ""
    requirement_id: str = ""
    requirement_title: str = ""
    kind: str
    kind_label: str
    operator: str
    expected: float
    expected_display: str
    actual: float | None = None
    actual_display: str = ""
    unit: str
    status: Literal["pass", "fail", "unknown"]
    status_label: str
    message: str
    quote: str = ""


class BidComplianceOut(BaseModel):
    facts: dict[str, float] = Field(default_factory=dict)
    results: list[ComplianceResultOut] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
    rules_count: int = 0


class QualificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    category: QualificationCategory
    category_label: str = ""
    name: str
    issuer: str
    cert_no: str
    level: str
    holder: str
    valid_until: date | None = None
    notes: str
    expired: bool = False
    created_at: UtcDatetime
    updated_at: UtcDatetime


class QualificationCreate(BaseModel):
    category: QualificationCategory = "certificate"
    name: str = Field(min_length=2, max_length=200)
    issuer: str = Field(default="", max_length=200)
    cert_no: str = Field(default="", max_length=120)
    level: str = Field(default="", max_length=80)
    holder: str = Field(default="", max_length=120)
    valid_until: date | None = None
    notes: str = Field(default="", max_length=1000)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 2:
            raise ValueError("资质名称至少 2 个字")
        return value


class QualificationUpdate(BaseModel):
    category: QualificationCategory | None = None
    name: str | None = Field(default=None, min_length=2, max_length=200)
    issuer: str | None = Field(default=None, max_length=200)
    cert_no: str | None = Field(default=None, max_length=120)
    level: str | None = Field(default=None, max_length=80)
    holder: str | None = Field(default=None, max_length=120)
    valid_until: date | None = None
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("name")
    @classmethod
    def _strip_optional_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if len(value) < 2:
            raise ValueError("资质名称至少 2 个字")
        return value
