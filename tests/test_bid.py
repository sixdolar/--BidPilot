"""标书助手测试：上传解析、后台抽取、错误分支、租户隔离与输出规范化。"""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.bid.extract import BidExtractionError, normalize_payload

SUMMARY: dict[str, Any] = {
    "project_name": "某局机房改造项目",
    "buyer": "某市大数据局",
    "budget": "480 万元",
    "deadline": "2026-12-20",
    "notes": "",
    "counts": {"total": 3, "qualification": 1, "scoring": 1, "disqualification": 1, "format": 0, "other": 0},
    "mandatory": 2,
}

ITEMS: list[dict[str, Any]] = [
    {
        "category": "qualification",
        "title": "具备 ISO27001 认证",
        "detail": "投标人须具备信息安全管理体系认证证书（ISO27001），并提供有效期内的扫描件。",
        "mandatory": True,
        "section": "第二章 3.1",
        "page": 12,
        "score": None,
        "ordinal": 0,
    },
    {
        "category": "disqualification",
        "title": "未按要求密封视为无效投标",
        "detail": "投标文件未按招标文件要求密封和标记的，其投标将被否决。",
        "mandatory": True,
        "section": "第三章 1.4",
        "page": 18,
        "score": None,
        "ordinal": 1,
    },
    {
        "category": "scoring",
        "title": "类似项目业绩每个得 3 分",
        "detail": "近三年每提供一个同类项目合同得 3 分，最高 15 分。",
        "mandatory": False,
        "section": "第四章 2.3",
        "page": 25,
        "score": 3.0,
        "ordinal": 2,
    },
]


@pytest.fixture()
def fake_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(settings: Any, text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        assert "招标" in text
        return dict(SUMMARY), [dict(item) for item in ITEMS]

    monkeypatch.setattr("app.core.bid.service.extract_requirements", fake)


TENDER_TEXT = (
    "第一章 招标公告\n"
    "本项目招标范围包括机房改造、综合布线、消防与空调系统，工期 90 天。\n"
    "投标人须具备电子与智能化工程专业承包二级及以上资质，并提供近三年类似业绩。\n"
)


def _wait_ready(client: TestClient, api_prefix: str, headers: dict[str, str], project_id: str) -> dict[str, Any]:
    detail: dict[str, Any] = {}
    for _ in range(120):
        response = client.get(f"{api_prefix}/bid/projects/{project_id}", headers=headers)
        assert response.status_code == 200, response.text
        detail = response.json()
        if detail["status"] != "extracting":
            return detail
        time.sleep(0.05)
    return detail


def test_upload_tender_and_extract(
    client: TestClient, api_prefix: str, owner_headers: dict[str, str], fake_extraction: None
) -> None:
    files = {"file": ("tender.txt", TENDER_TEXT, "text/plain")}
    response = client.post(
        f"{api_prefix}/bid/projects",
        files=files,
        data={"name": "机房改造项目"},
        headers=owner_headers,
    )
    assert response.status_code == 202, response.text
    project = response.json()
    assert project["status"] == "extracting"
    assert project["name"] == "机房改造项目"

    detail = _wait_ready(client, api_prefix, owner_headers, project["id"])
    assert detail["status"] == "ready", detail
    assert detail["counts"]["total"] == 3
    assert [item["category"] for item in detail["requirements"]] == ["qualification", "disqualification", "scoring"]
    assert detail["requirements"][1]["mandatory"] is True
    assert detail["requirements"][1]["category_label"] == "废标条款"
    assert detail["requirements"][2]["score"] == 3.0

    listing = client.get(f"{api_prefix}/bid/projects", headers=owner_headers)
    assert listing.status_code == 200
    assert any(row["id"] == project["id"] for row in listing.json())

    deleted = client.delete(f"{api_prefix}/bid/projects/{project['id']}", headers=owner_headers)
    assert deleted.status_code == 204
    gone = client.get(f"{api_prefix}/bid/projects/{project['id']}", headers=owner_headers)
    assert gone.status_code == 404


def test_upload_rejects_unsupported_file(client: TestClient, api_prefix: str, owner_headers: dict[str, str]) -> None:
    files = {"file": ("tender.exe", b"MZ\x90\x00", "application/octet-stream")}
    response = client.post(f"{api_prefix}/bid/projects", files=files, headers=owner_headers)
    assert response.status_code == 400
    assert "不支持的文件类型" in response.json()["error"]["message"]


def test_extraction_failure_marks_project(
    client: TestClient, api_prefix: str, owner_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing(settings: Any, text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        raise BidExtractionError("调用大模型失败：鉴权失败")

    monkeypatch.setattr("app.core.bid.service.extract_requirements", failing)

    files = {"file": ("tender.txt", "招标文件正文，长度足够形成有效文本。" * 3, "text/plain")}
    response = client.post(f"{api_prefix}/bid/projects", files=files, headers=owner_headers)
    assert response.status_code == 202, response.text
    project_id = response.json()["id"]

    detail = _wait_ready(client, api_prefix, owner_headers, project_id)
    assert detail["status"] == "failed"
    assert "鉴权失败" in detail["error"]
    assert detail["requirements"] == []


def test_tenant_cannot_read_others_project(
    client: TestClient, api_prefix: str, owner_headers: dict[str, str], fake_extraction: None
) -> None:
    files = {"file": ("tender.txt", "招标文件：本项目要求投标人具备相应资质。" * 3, "text/plain")}
    created = client.post(f"{api_prefix}/bid/projects", files=files, headers=owner_headers)
    assert created.status_code == 202, created.text
    project_id = created.json()["id"]

    registered = client.post(
        f"{api_prefix}/auth/register",
        json={
            "email": "bid-vendor@vendor-corp.com",
            "password": "Vendor@123456",
            "tenant_name": "投标咨询公司",
        },
    )
    assert registered.status_code == 201, registered.text
    other = {"Authorization": f"Bearer {registered.json()['access_token']}"}

    assert client.get(f"{api_prefix}/bid/projects/{project_id}", headers=other).status_code == 404
    assert client.delete(f"{api_prefix}/bid/projects/{project_id}", headers=other).status_code == 404


def test_normalize_payload_filters_and_fills() -> None:
    payload = {
        "summary": {"project_name": "智慧园区", "buyer": "管委会", "budget": "", "deadline": "", "notes": "x" * 500},
        "requirements": [
            {
                "category": "disqualification",
                "title": "未缴纳保证金",
                "detail": "未在截止时间前缴纳投标保证金的，投标无效。",
                "mandatory": "false",
                "section": "第三章",
                "page": "20",
            },
            {"category": "unknown-kind", "detail": "须提供三年审计报告。", "mandatory": "yes"},
            {"title": "", "detail": ""},
            "not-a-dict",
            {"category": "scoring", "title": "业绩得分", "detail": "每个业绩得 2 分", "score": "2 分/个"},
            {
                "category": "format",
                "title": "保证金",
                "detail": "未在截止时间前缴纳投标保证金的，投标无效。",
            },
            {"category": "format", "title": "密封要求", "detail": "未按招标文件要求密封的，按废标处理。"},
            {
                "category": "format",
                "title": "保证金重复项",
                "detail": "未在截止时间前缴纳投标保证金的，投标无效。将被废标处理。",
            },
        ],
    }
    summary, requirements = normalize_payload(payload)

    assert summary["project_name"] == "智慧园区"
    assert len(summary["notes"]) == 200
    assert requirements[0]["mandatory"] is True
    assert requirements[0]["page"] == 20
    assert requirements[1]["category"] == "other"
    assert requirements[1]["mandatory"] is True
    assert requirements[2]["category"] == "scoring"
    assert requirements[2]["score"] == 2.0
    assert requirements[2]["mandatory"] is False
    assert requirements[3]["category"] == "disqualification"
    assert summary["counts"]["total"] == 4
    assert summary["counts"]["disqualification"] == 2
