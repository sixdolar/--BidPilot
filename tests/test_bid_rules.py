"""合规规则引擎：规则归一化、确定性判定、投标信息接口与导出的合规章节。"""

from __future__ import annotations

import asyncio
import io
import time
from typing import Any

import pytest
from docx import Document
from fastapi.testclient import TestClient

from app.core.bid.rules import (
    MAX_RULE_CANDIDATES,
    _merge_inferred,
    _rule_candidates,
    clean_facts,
    compliance_counts,
    evaluate_rules,
    infer_rules,
    normalize_rules,
)

KNOWN_IDS = {"r-price", "r-validity", "r-duration", "r-warranty", "r-deposit"}

RAW_RULES: dict[str, Any] = {
    "rules": [
        {
            "requirement_id": "r-price",
            "kind": "price_limit",
            "operator": "<=",
            "value": 486,
            "quote": "最高限价 486 万元",
        },
        {"requirement_id": "r-validity", "kind": "validity_days", "operator": ">=", "value": 90},
        {"requirement_id": "r-duration", "kind": "duration_days", "operator": "<=", "value": 120},
        {"requirement_id": "r-warranty", "kind": "warranty_years", "operator": ">=", "value": 3},
        {"requirement_id": "r-deposit", "kind": "deposit_amount", "operator": ">=", "value": 5},
        # 以下都应被丢弃
        {"requirement_id": "r-unknown", "kind": "price_limit", "value": 100},
        {"requirement_id": "r-price", "kind": "not_a_kind", "value": 1},
        {"requirement_id": "r-price", "kind": "validity_days", "value": -1},
    ]
}


def test_normalize_rules_converts_wan_and_drops_invalid() -> None:
    rules = normalize_rules(RAW_RULES, KNOWN_IDS)
    kinds = [rule["kind"] for rule in rules]
    assert len(rules) == 5
    assert kinds == ["price_limit", "validity_days", "duration_days", "warranty_years", "deposit_amount"]
    assert rules[0]["value"] == 4_860_000  # 486 万元 → 元
    assert rules[0]["operator"] == "<="
    assert rules[0]["unit"] == "元"
    assert rules[1]["value"] == 90
    assert rules[0]["quote"] == "最高限价 486 万元"


def test_normalize_rules_applies_default_operator() -> None:
    payload = {"rules": [{"requirement_id": "r-price", "kind": "price_limit", "operator": ">", "value": 100}]}
    rules = normalize_rules(payload, KNOWN_IDS)
    assert rules[0]["operator"] == "<="  # 非法操作符回默认
    assert rules[0]["value"] == 1_000_000  # 100 万元口径


def test_normalize_rules_money_scale_heuristic() -> None:
    payload = {
        "rules": [
            {"requirement_id": "r-deposit", "kind": "deposit_amount", "value": 5},
            {"requirement_id": "r-price", "kind": "price_limit", "value": 486},
            {"requirement_id": "r-price", "kind": "deposit_amount", "value": 50000},
        ]
    }
    values = [rule["value"] for rule in normalize_rules(payload, KNOWN_IDS)]
    # 5 → 5 万元；486 → 486 万元；第三条 50000 与第一条数值相同，按 (kind, value) 去重
    assert values == [50_000, 4_860_000]


def test_normalize_rules_dedupes_same_constraint_across_requirements() -> None:
    payload = {
        "rules": [
            {"requirement_id": "r-deposit", "kind": "deposit_amount", "value": 5},
            {"requirement_id": "r-format", "kind": "deposit_amount", "value": 50000},
        ]
    }
    rules = normalize_rules(payload, KNOWN_IDS)
    assert len(rules) == 1
    assert rules[0]["value"] == 50_000
    assert rules[0]["requirement_id"] == "r-deposit"


def test_rule_candidates_filter_and_prioritize() -> None:
    items = [{"id": f"r{i}", "category": "other", "title": f"工期要求 {i}", "detail": "响应即可"} for i in range(5)]
    items.append({"id": "r-price", "category": "format", "title": "最高限价", "detail": "486 万元"})
    items.append({"id": "r-deposit", "category": "disqualification", "title": "未提交保证金", "detail": "废标"})
    candidates = _rule_candidates(items)
    ids = [item["id"] for item in candidates]
    assert ids[0] == "r-deposit"  # 废标优先
    assert "r-price" in ids
    # 不带数值线索的条目不会进入候选，避免真实标书几十条要求把提示词撑满。
    assert _rule_candidates([{"id": "r-x", "category": "other", "title": "服务方案", "detail": "提供方案"}]) == []


def test_rule_candidates_are_capped() -> None:
    many = [{"id": f"r{i}", "category": "other", "title": f"工期要求 {i}", "detail": "响应即可"} for i in range(30)]
    assert len(_rule_candidates(many)) == MAX_RULE_CANDIDATES


def test_infer_rules_reads_numbers_when_model_misses() -> None:
    items = [
        {"id": "r-price", "category": "other", "title": "预算金额", "detail": "预算金额（元）：870000"},
        {"id": "r-duration", "category": "other", "title": "服务期", "detail": "服务期为合同签订后1年"},
        {"id": "r-warranty", "category": "other", "title": "质保期", "detail": "质保期 24 个月"},
        {"id": "r-deposit", "category": "format", "title": "投标保证金", "detail": "投标保证金 5 万元"},
    ]
    by_kind = {rule["kind"]: rule for rule in infer_rules(items, {"r-price", "r-duration", "r-warranty", "r-deposit"})}

    assert by_kind["price_limit"]["value"] == 870000
    assert by_kind["duration_days"]["value"] == 365
    assert by_kind["warranty_years"]["value"] == 2
    assert by_kind["deposit_amount"]["value"] == 50000
    # 未知 id 的条目不会被兜底规则引用，避免外键写入失败。
    assert infer_rules(items, {"r-price"})[0]["requirement_id"] == "r-price"


def test_infer_rules_understands_chinese_numerals() -> None:
    items = [
        {"id": "r-service", "category": "other", "title": "服务期限", "detail": "服务期限一年"},
        {"id": "r-warranty", "category": "other", "title": "质保期", "detail": "质保期三年"},
        {"id": "r-validity", "category": "disqualification", "title": "投标有效期", "detail": "投标有效期九十天"},
    ]
    by_kind = {rule["kind"]: rule for rule in infer_rules(items, {"r-service", "r-warranty", "r-validity"})}

    assert by_kind["duration_days"]["value"] == 365
    assert by_kind["warranty_years"]["value"] == 3
    assert by_kind["validity_days"]["value"] == 90


def test_infer_rules_prefers_title_hint_over_history_dates() -> None:
    items = [
        {
            "id": "r-history",
            "category": "scoring",
            "title": "合同业绩 6 分",
            "detail": "提供 2023 年 1 月 1 日起至今签订的合同，单份合同服务期限≥12 个月，每份得 2 分。",
        },
        {"id": "r-service", "category": "other", "title": "服务期限", "detail": "服务期限一年。"},
    ]
    by_kind = {rule["kind"]: rule for rule in infer_rules(items, {"r-history", "r-service"})}

    assert by_kind["duration_days"]["requirement_id"] == "r-service"
    assert by_kind["duration_days"]["value"] == 365


def test_merge_prefers_regex_duration_when_model_adds_extension() -> None:
    model_rules = [
        {
            "requirement_id": "r1",
            "kind": "duration_days",
            "operator": "<=",
            "value": 730.0,
            "unit": "天",
            "quote": "服务期 1 年，最多延长 1 年",
        }
    ]
    inferred = [
        {
            "requirement_id": "r1",
            "kind": "duration_days",
            "operator": "<=",
            "value": 365.0,
            "unit": "天",
            "quote": "服务期",
        }
    ]

    merged = _merge_inferred(model_rules, inferred)

    assert len(merged) == 1
    assert merged[0]["value"] == 365.0


def test_evaluate_rules_is_deterministic_and_sorted() -> None:
    rules = normalize_rules(RAW_RULES, KNOWN_IDS)
    facts = {"price_wan": 500, "validity_days": 120, "duration_days": 110, "warranty_years": 3, "deposit_wan": 5}
    results = evaluate_rules(rules, facts)
    by_kind = {item["kind"]: item for item in results}
    assert results[0]["status"] == "fail"  # 不通过排最前
    assert by_kind["price_limit"]["status"] == "fail"
    assert "超过最高限价" in by_kind["price_limit"]["message"]
    assert "超出 14 万元" in by_kind["price_limit"]["message"]
    assert by_kind["duration_days"]["status"] == "pass"
    assert by_kind["validity_days"]["status"] == "pass"
    assert by_kind["price_limit"]["actual"] == 5_000_000  # 万元 → 元


def test_evaluate_rules_marks_missing_facts_unknown() -> None:
    rules = normalize_rules(RAW_RULES, KNOWN_IDS)
    results = evaluate_rules(rules, {"price_wan": 400})
    statuses = [item["status"] for item in results]
    assert statuses.count("unknown") == 4
    assert compliance_counts(results) == {"pass": 1, "fail": 0, "unknown": 4, "total": 5}


def test_clean_facts_ignores_blank_and_non_positive() -> None:
    assert clean_facts({"price_wan": "0", "validity_days": 90, "junk": 5}) == {"validity_days": 90.0}
    assert clean_facts({"price_wan": None, "deposit_wan": ""}) == {}


# ---------------------------------------------------------------- 接口

ITEMS: list[dict[str, Any]] = [
    {
        "category": "other",
        "title": "最高限价与投标有效期",
        "detail": "本项目最高限价 486 万元，投标有效期不少于 90 日。",
        "mandatory": True,
        "section": "第二章",
        "page": 5,
    },
    {
        "category": "disqualification",
        "title": "未密封即废标",
        "detail": "投标文件未按要求密封的，投标无效。",
        "mandatory": True,
        "section": "第三章",
        "page": 15,
    },
]

SUMMARY: dict[str, Any] = {
    "project_name": "规则引擎测试项目",
    "buyer": "某市大数据局",
    "budget": "486 万元",
    "deadline": "2026-12-20",
    "notes": "",
}


@pytest.fixture()
def fake_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_extract(settings: Any, text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return dict(SUMMARY), [dict(item) for item in ITEMS]

    async def fake_rules(settings: Any, requirements: list[dict[str, Any]]) -> list[dict[str, Any]]:
        requirement_id = requirements[0]["id"]
        return [
            {
                "requirement_id": requirement_id,
                "kind": "price_limit",
                "operator": "<=",
                "value": 4_860_000,
                "unit": "元",
                "quote": "本项目最高限价 486 万元",
            },
            {
                "requirement_id": requirement_id,
                "kind": "validity_days",
                "operator": ">=",
                "value": 90,
                "unit": "天",
                "quote": "投标有效期不少于 90 日",
            },
        ]

    monkeypatch.setattr("app.core.bid.service.extract_requirements", fake_extract)
    monkeypatch.setattr("app.core.bid.service.extract_rules", fake_rules)


def _create_project(client: TestClient, api_prefix: str, headers: dict[str, str]) -> dict[str, Any]:
    files = {"file": ("tender.txt", "招标文件：最高限价 486 万元，投标有效期 90 日。" * 3, "text/plain")}
    response = client.post(f"{api_prefix}/bid/projects", files=files, headers=headers)
    assert response.status_code == 202, response.text
    return response.json()


def _wait_ready(client: TestClient, api_prefix: str, headers: dict[str, str], project_id: str) -> dict[str, Any]:
    detail: dict[str, Any] = {}
    for _ in range(200):
        detail = client.get(f"{api_prefix}/bid/projects/{project_id}", headers=headers).json()
        if detail["status"] != "extracting":
            return detail
        time.sleep(0.05)
    return detail


def test_rules_and_compliance_flow(
    client: TestClient,
    api_prefix: str,
    owner_headers: dict[str, str],
    fake_pipeline: None,
) -> None:
    project = _create_project(client, api_prefix, owner_headers)
    detail = _wait_ready(client, api_prefix, owner_headers, project["id"])
    assert detail["status"] == "ready", detail

    rules = client.get(f"{api_prefix}/bid/projects/{project['id']}/rules", headers=owner_headers).json()
    assert len(rules) == 2
    assert rules[0]["kind_label"] == "最高限价"
    assert rules[0]["requirement_title"] == "最高限价与投标有效期"

    empty = client.get(f"{api_prefix}/bid/projects/{project['id']}/compliance", headers=owner_headers).json()
    assert empty["rules_count"] == 2
    assert empty["counts"] == {"pass": 0, "fail": 0, "unknown": 2, "total": 2}

    saved = client.put(
        f"{api_prefix}/bid/projects/{project['id']}/facts",
        json={"price_wan": 500, "validity_days": 120},
        headers=owner_headers,
    )
    assert saved.status_code == 200, saved.text
    data = saved.json()
    assert data["facts"] == {"price_wan": 500.0, "validity_days": 120.0}
    assert data["counts"] == {"pass": 1, "fail": 1, "unknown": 0, "total": 2}
    assert data["results"][0]["status"] == "fail"
    assert "超过最高限价" in data["results"][0]["message"]

    again = client.get(f"{api_prefix}/bid/projects/{project['id']}/compliance", headers=owner_headers).json()
    assert again["facts"] == {"price_wan": 500.0, "validity_days": 120.0}

    exported = client.get(f"{api_prefix}/bid/projects/{project['id']}/export", headers=owner_headers)
    assert exported.status_code == 200, exported.text
    document = Document(io.BytesIO(exported.content))
    parts = [paragraph.text for paragraph in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    text = "\n".join(parts)
    assert "合规自检（规则引擎）" in text
    assert "不通过" in text
    assert "超过最高限价" in text


def test_facts_returns_409_while_extracting(
    client: TestClient,
    api_prefix: str,
    owner_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow(settings: Any, text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        await asyncio.sleep(0.6)
        return dict(SUMMARY), [dict(item) for item in ITEMS]

    monkeypatch.setattr("app.core.bid.service.extract_requirements", slow)
    project = _create_project(client, api_prefix, owner_headers)

    response = client.put(
        f"{api_prefix}/bid/projects/{project['id']}/facts",
        json={"price_wan": 500},
        headers=owner_headers,
    )
    assert response.status_code == 409
    assert "尚未解析完成" in response.json()["error"]["message"]
    _wait_ready(client, api_prefix, owner_headers, project["id"])


def test_facts_validation_rejects_negative(
    client: TestClient, api_prefix: str, owner_headers: dict[str, str], fake_pipeline: None
) -> None:
    project = _create_project(client, api_prefix, owner_headers)
    _wait_ready(client, api_prefix, owner_headers, project["id"])
    response = client.put(
        f"{api_prefix}/bid/projects/{project['id']}/facts",
        json={"price_wan": -1},
        headers=owner_headers,
    )
    assert response.status_code == 422
