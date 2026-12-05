"""资质自查与应答草稿：规则匹配、模型结果合并、后台任务状态机与租户隔离。"""

from __future__ import annotations

import asyncio
import io
import time
from datetime import date, datetime
from typing import Any

import pytest
from docx import Document
from fastapi.testclient import TestClient

from app.core.bid.check import is_expired, match_score, merge_llm, rule_check
from app.core.bid.export import DOCX_MIME, build_tender_docx

QUALS: list[dict[str, Any]] = [
    {
        "id": "q-iso",
        "name": "ISO 27001 信息安全管理体系认证证书",
        "category": "certificate",
        "category_label": "资质证书",
        "cert_no": "IS-2025-0815",
        "level": "认证范围：软件开发",
        "holder": "示例企业",
        "valid_until": "2027-08-15",
        "notes": "",
    },
    {
        "id": "q-old",
        "name": "信息安全管理体系旧版认证",
        "category": "certificate",
        "category_label": "资质证书",
        "cert_no": "IS-2021-0001",
        "level": "",
        "holder": "示例企业",
        "valid_until": "2024-01-31",
        "notes": "",
    },
    {
        "id": "q-perf",
        "name": "某市政务云平台建设项目",
        "category": "performance",
        "category_label": "业绩案例",
        "cert_no": "",
        "level": "2024 年",
        "holder": "示例企业",
        "valid_until": "",
        "notes": "",
    },
]


def test_rule_check_manual_for_procedural_clauses() -> None:
    requirement = {
        "id": "r-1",
        "category": "disqualification",
        "title": "未按要求密封视为无效投标",
        "detail": "投标文件未按招标文件要求密封和标记的，其投标将被否决。",
    }
    result = rule_check(requirement, QUALS)
    assert result["status"] == "manual"
    assert result["matched_name"] == ""


def test_rule_check_satisfied_when_valid_certificate_matches() -> None:
    requirement = {
        "id": "r-2",
        "category": "qualification",
        "title": "具备 ISO 27001 认证",
        "detail": "投标人须提供有效期内的 ISO 27001 信息安全管理体系认证证书。",
    }
    result = rule_check(requirement, QUALS, today=date(2026, 12, 5))
    assert result["status"] == "satisfied"
    assert result["matched_name"] == "ISO 27001 信息安全管理体系认证证书"
    assert result["expired"] is False


def test_rule_check_downgrades_expired_certificate() -> None:
    requirement = {
        "id": "r-3",
        "category": "qualification",
        "title": "旧版认证仍在有效期",
        "detail": "信息安全管理体系旧版认证须在有效期内。",
    }
    result = rule_check(requirement, [QUALS[1]], today=date(2026, 12, 5))
    assert result["status"] == "uncertain"
    assert result["expired"] is True
    assert "已过期" in result["reason"]


def test_rule_check_missing_when_library_empty() -> None:
    requirement = {"id": "r-4", "category": "qualification", "title": "营业执照", "detail": "提供营业执照副本。"}
    result = rule_check(requirement, [])
    assert result["status"] == "missing"
    assert "资质库为空" in result["reason"]


def test_merge_llm_cannot_override_expiry() -> None:
    base = {
        "status": "satisfied",
        "reason": "规则命中",
        "matched_name": "旧证书",
        "confidence": 0.9,
        "expired": True,
    }
    merged = merge_llm(base, {"status": "satisfied", "matched": "旧证书", "reason": "模型认为有效"})
    assert merged["status"] == "uncertain"
    assert "过期" in merged["reason"]


def test_merge_llm_respects_model_missing() -> None:
    base = {"status": "satisfied", "reason": "规则命中", "matched_name": "ISO", "confidence": 0.8, "expired": False}
    merged = merge_llm(base, {"status": "missing", "matched": "", "reason": "证书范围不含集成"})
    assert merged["status"] == "missing"
    assert "证书范围" in merged["reason"]


def test_helpers_sanity() -> None:
    assert is_expired("2024-01-31", today=date(2026, 12, 5)) is True
    assert is_expired("", today=date(2026, 12, 5)) is False
    assert match_score("ISO 27001 信息安全认证", "ISO 27001 信息安全管理体系认证证书") > 0.3


# ---------------------------------------------------------------- 后台任务接口

SUMMARY: dict[str, Any] = {
    "project_name": "政务云平台",
    "buyer": "某市大数据局",
    "budget": "480 万元",
    "deadline": "2026-12-20",
    "notes": "",
}

ITEMS: list[dict[str, Any]] = [
    {
        "category": "qualification",
        "title": "具备 ISO27001 认证",
        "detail": "投标人须具备信息安全管理体系认证证书（ISO27001）。",
        "mandatory": True,
        "section": "第二章",
        "page": 8,
    },
    {
        "category": "disqualification",
        "title": "未密封即废标",
        "detail": "投标文件未按要求密封的，投标无效。",
        "mandatory": True,
        "section": "第三章",
        "page": 15,
    },
    {
        "category": "scoring",
        "title": "类似项目业绩",
        "detail": "近三年每提供一个同类项目得 3 分。",
        "mandatory": False,
        "section": "第四章",
        "page": 22,
        "score": 3,
    },
]


@pytest.fixture()
def fake_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(settings: Any, text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return dict(SUMMARY), [dict(item) for item in ITEMS]

    monkeypatch.setattr("app.core.bid.service.extract_requirements", fake)


@pytest.fixture()
def fake_check(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(settings: Any, requirements: list[dict[str, Any]], quals: list[dict[str, Any]]) -> dict[str, Any]:
        results = {}
        for row in requirements:
            if row["category"] == "qualification":
                results[row["id"]] = {
                    "status": "satisfied",
                    "reason": "资质库中存在有效 ISO27001",
                    "matched_name": "ISO 27001 信息安全管理体系认证证书",
                    "confidence": 0.9,
                }
            elif row["category"] == "scoring":
                results[row["id"]] = {
                    "status": "uncertain",
                    "reason": "业绩数量需人工核对",
                    "matched_name": "",
                    "confidence": None,
                }
            else:
                results[row["id"]] = {
                    "status": "manual",
                    "reason": "程序性条款人工核对",
                    "matched_name": "",
                    "confidence": None,
                }
        return results

    monkeypatch.setattr("app.core.bid.service.check_requirements", fake)


@pytest.fixture()
def fake_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(settings: Any, requirement: dict[str, Any], hits: list[Any], matched_name: str) -> str:
        return f"针对「{requirement['title']}」的应答草稿，引用知识库 [1]。"

    monkeypatch.setattr("app.core.bid.service.generate_draft", fake)


def _create_project(client: TestClient, api_prefix: str, headers: dict[str, str]) -> dict[str, Any]:
    files = {"file": ("tender.txt", "招标文件：本项目要求投标人具备相应资质，密封递交。" * 3, "text/plain")}
    response = client.post(f"{api_prefix}/bid/projects", files=files, headers=headers)
    assert response.status_code == 202, response.text
    return response.json()


def _wait_state(
    client: TestClient, api_prefix: str, headers: dict[str, str], project_id: str, field: str
) -> dict[str, Any]:
    detail: dict[str, Any] = {}
    for _ in range(200):
        detail = client.get(f"{api_prefix}/bid/projects/{project_id}", headers=headers).json()
        if field == "status":
            if detail["status"] != "extracting":
                return detail
        elif (detail.get(field) or {}).get("state") in {"done", "failed"}:
            return detail
        time.sleep(0.05)
    return detail


def test_check_and_draft_task_flow(
    client: TestClient,
    api_prefix: str,
    owner_headers: dict[str, str],
    fake_extraction: None,
    fake_check: None,
    fake_draft: None,
) -> None:
    project = _create_project(client, api_prefix, owner_headers)
    detail = _wait_state(client, api_prefix, owner_headers, project["id"], "status")
    assert detail["status"] == "ready", detail

    started = client.post(f"{api_prefix}/bid/projects/{project['id']}/check", headers=owner_headers)
    assert started.status_code == 202, started.text
    assert started.json()["state"] == "checking"

    detail = _wait_state(client, api_prefix, owner_headers, project["id"], "check")
    assert detail["check"]["state"] == "done", detail["check"]
    assert detail["check"]["counts"] == {"satisfied": 1, "missing": 0, "uncertain": 1, "manual": 1, "total": 3}
    statuses = {row["category"]: row["status"] for row in detail["requirements"]}
    assert statuses == {"qualification": "satisfied", "disqualification": "manual", "scoring": "uncertain"}
    assert detail["requirements"][0]["status_label"] == "已满足"

    started = client.post(f"{api_prefix}/bid/projects/{project['id']}/drafts", headers=owner_headers)
    assert started.status_code == 202, started.text
    detail = _wait_state(client, api_prefix, owner_headers, project["id"], "draft")
    assert detail["draft"]["state"] == "done", detail["draft"]
    assert detail["draft"]["count"] == 2
    drafted = [row for row in detail["requirements"] if row["draft"]]
    assert len(drafted) == 2
    assert all("应答草稿" in row["draft"] for row in drafted)


def test_check_returns_409_while_extracting(
    client: TestClient, api_prefix: str, owner_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow(settings: Any, text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        await asyncio.sleep(0.6)
        return dict(SUMMARY), [dict(item) for item in ITEMS]

    monkeypatch.setattr("app.core.bid.service.extract_requirements", slow)
    project = _create_project(client, api_prefix, owner_headers)

    response = client.post(f"{api_prefix}/bid/projects/{project['id']}/check", headers=owner_headers)
    assert response.status_code == 409
    assert "尚未解析完成" in response.json()["error"]["message"]
    _wait_state(client, api_prefix, owner_headers, project["id"], "status")


def test_other_tenant_cannot_start_tasks(
    client: TestClient,
    api_prefix: str,
    owner_headers: dict[str, str],
    fake_extraction: None,
) -> None:
    project = _create_project(client, api_prefix, owner_headers)
    _wait_state(client, api_prefix, owner_headers, project["id"], "status")

    registered = client.post(
        f"{api_prefix}/auth/register",
        json={
            "email": "check-vendor@vendor-corp.com",
            "password": "Vendor@123456",
            "tenant_name": "自查测试公司",
        },
    )
    assert registered.status_code == 201, registered.text
    other = {"Authorization": f"Bearer {registered.json()['access_token']}"}

    for action in ("check", "drafts"):
        response = client.post(f"{api_prefix}/bid/projects/{project['id']}/{action}", headers=other)
        assert response.status_code == 404, response.text


def test_export_returns_docx(
    client: TestClient,
    api_prefix: str,
    owner_headers: dict[str, str],
    fake_extraction: None,
    fake_check: None,
    fake_draft: None,
) -> None:
    project = _create_project(client, api_prefix, owner_headers)
    _wait_state(client, api_prefix, owner_headers, project["id"], "status")
    assert client.post(f"{api_prefix}/bid/projects/{project['id']}/check", headers=owner_headers).status_code == 202
    _wait_state(client, api_prefix, owner_headers, project["id"], "check")
    assert client.post(f"{api_prefix}/bid/projects/{project['id']}/drafts", headers=owner_headers).status_code == 202
    _wait_state(client, api_prefix, owner_headers, project["id"], "draft")

    response = client.get(f"{api_prefix}/bid/projects/{project['id']}/export", headers=owner_headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(DOCX_MIME)
    assert "attachment" in response.headers["content-disposition"]
    assert response.content[:2] == b"PK"
    assert len(response.content) > 5000

    document = Document(io.BytesIO(response.content))
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "投标应答文件" in text
    assert "废标风险清单" in text
    assert "待补充材料清单" in text


def test_export_returns_409_while_extracting(
    client: TestClient, api_prefix: str, owner_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow(settings: Any, text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        await asyncio.sleep(0.6)
        return dict(SUMMARY), [dict(item) for item in ITEMS]

    monkeypatch.setattr("app.core.bid.service.extract_requirements", slow)
    project = _create_project(client, api_prefix, owner_headers)
    response = client.get(f"{api_prefix}/bid/projects/{project['id']}/export", headers=owner_headers)
    assert response.status_code == 409
    _wait_state(client, api_prefix, owner_headers, project["id"], "status")


def test_build_tender_docx_collects_todos() -> None:
    from types import SimpleNamespace

    project = SimpleNamespace(
        name="测试项目",
        filename="tender.docx",
        summary={
            "buyer": "某局",
            "budget": "100 万元",
            "deadline": "2026-12-31",
            "check": {"counts": {"satisfied": 1, "missing": 1, "uncertain": 0, "manual": 1}},
        },
    )
    requirements = [
        SimpleNamespace(
            id="r1",
            category="qualification",
            title="营业执照",
            detail="提供营业执照副本。",
            score=None,
        ),
        SimpleNamespace(
            id="r2",
            category="disqualification",
            title="未密封即废标",
            detail="未密封的投标文件将被否决。",
            score=None,
        ),
        SimpleNamespace(
            id="r3",
            category="scoring",
            title="同类业绩",
            detail="每提供一个得 2 分。",
            score=2,
        ),
    ]
    checks = {
        "r1": SimpleNamespace(
            status="missing",
            reason="资质库中没有营业执照",
            matched_name="",
            draft="我方理解该要求。\n\n待补充：营业执照副本扫描件。",
        ),
        "r2": SimpleNamespace(status="manual", reason="程序性条款", matched_name="", draft=""),
        "r3": SimpleNamespace(status="uncertain", reason="业绩需核对", matched_name="", draft=""),
    }

    payload = build_tender_docx(
        project=project,
        requirements=requirements,
        checks=checks,
        tenant_name="示例企业",
        generated_at=datetime(2026, 12, 5, 9, 30),
    )
    assert payload[:2] == b"PK"
    document = Document(io.BytesIO(payload))
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "测试项目 投标应答文件" in text
    assert "营业执照副本扫描件" in text
    table_text = "\n".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
    assert "未密封即废标" in table_text
    assert "营业执照副本扫描件" in table_text
