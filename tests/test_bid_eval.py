"""评测指标的纯函数测试：不调用模型，保证评分逻辑本身可回归。"""

from __future__ import annotations

from app.core.bid.evaluation import (
    aggregate,
    hits_all,
    match_requirement,
    normalize_text,
    score_compliance,
    score_requirements,
    score_rules,
)


def test_normalize_text_strips_punctuation_and_space() -> None:
    assert normalize_text("最高限价 486 万元") == normalize_text("最高限价486万元")
    assert normalize_text("ISO27001（信息安全）") == "iso27001信息安全"


def test_hits_all_requires_every_keyword() -> None:
    text = "提供有效的营业执照副本，经营范围包含软件开发"
    assert hits_all(text, ["营业执照", "经营范围"])
    assert not hits_all(text, ["营业执照", "ISO27001"])
    assert not hits_all(text, [])


def test_match_requirement_checks_title_and_detail() -> None:
    gold = {"must_contain": ["保证金", "5 万元"]}
    assert match_requirement(gold, {"title": "未足额提交投标保证金", "detail": "人民币 5 万元的"})
    assert not match_requirement(gold, {"title": "投标保证金", "detail": "人民币 2 万元"})


def test_score_requirements_recall_precision_and_category() -> None:
    gold = [
        {"id": "g1", "label": "营业执照", "category": "qualification", "must_contain": ["营业执照"]},
        {"id": "g2", "label": "保证金", "category": "disqualification", "must_contain": ["保证金"]},
    ]
    pred = [
        {"title": "营业执照要求", "detail": "提供营业执照副本", "category": "qualification"},
        {"title": "投标保证金", "detail": "提交保证金 5 万元", "category": "format"},
        {"title": "无关要求", "detail": "提供彩页", "category": "other"},
    ]
    score = score_requirements(gold, pred)
    assert score["matched"] == 2
    assert score["recall"] == 1.0
    assert score["precision"] == round(2 / 3, 4)
    assert score["category_accuracy"] == 0.5
    assert score["disqualification_recall"] == 1.0
    assert score["extras"] == ["无关要求（other）"]


def test_score_requirements_allows_one_pred_to_cover_multiple_gold() -> None:
    """模型把多个评分项合并成一条时，召回不应被重复扣分。"""
    gold = [
        {"id": "g1", "label": "实施方案", "category": "scoring", "must_contain": ["实施方案"]},
        {"id": "g2", "label": "售后服务", "category": "scoring", "must_contain": ["售后服务"]},
    ]
    pred = [
        {
            "title": "技术部分 40 分",
            "detail": "技术参数响应 20 分、实施方案 10 分、售后服务 10 分",
            "category": "scoring",
        }
    ]
    score = score_requirements(gold, pred)
    assert score["matched"] == 2
    assert score["recall"] == 1.0
    assert score["precision"] == 1.0
    assert score["extras"] == []


def test_score_requirements_counts_duplicate_prediction_as_matched() -> None:
    """同一信息抽成两条：两条都命中标注，不算误抽。"""
    gold = [{"id": "g1", "label": "营业执照", "category": "qualification", "must_contain": ["营业执照"]}]
    pred = [
        {"title": "营业执照副本", "detail": "经营范围含软件开发", "category": "qualification"},
        {"title": "营业执照", "detail": "提供副本", "category": "qualification"},
        {"title": "彩页要求", "detail": "提供产品彩页", "category": "other"},
    ]
    score = score_requirements(gold, pred)
    assert score["recall"] == 1.0
    assert score["precision"] == round(2 / 3, 4)
    assert score["extras"] == ["彩页要求（other）"]


def test_score_requirements_reports_missing() -> None:
    gold = [{"id": "g1", "label": "3C 认证", "category": "qualification", "must_contain": ["3C"]}]
    score = score_requirements(gold, [{"title": "营业执照", "detail": "副本", "category": "qualification"}])
    assert score["matched"] == 0
    assert score["missing"] == ["3C 认证"]
    assert score["recall"] == 0.0


def test_score_rules_matches_value_and_ignores_operator() -> None:
    gold = [
        {"kind": "price_limit", "value": 4860000},
        {"kind": "duration_days", "value": 120, "operator": "<="},
    ]
    pred = [
        {"kind": "price_limit", "value": 4_860_000.0, "operator": "<="},
        {"kind": "duration_days", "value": 120, "operator": ">="},
        {"kind": "validity_days", "value": 90, "operator": ">="},
    ]

    score = score_rules(gold, pred)

    # 方向错误交给 compliance 判定准确率去暴露；规则指标只看数值有没有读到。
    assert score["matched"] == 2
    assert score["recall"] == 1.0
    assert score["precision"] == round(2 / 3, 4)


def test_score_compliance_reports_wrong_verdict() -> None:
    expected = {"price_limit": "fail", "deposit_amount": "pass"}
    results = [
        {"kind": "price_limit", "status": "pass"},
        {"kind": "deposit_amount", "status": "pass"},
    ]
    score = score_compliance(expected, results)
    assert score["accuracy"] == 0.5
    assert score["wrong"] == ["price_limit: 期望 fail，实际 pass"]


def test_aggregate_uses_macro_average() -> None:
    cases = [
        {
            "requirements": {"recall": 1.0, "precision": 1.0, "category_accuracy": 1.0, "disqualification_recall": 1.0},
            "rules": {"recall": 1.0, "precision": 1.0},
            "compliance": {"accuracy": 1.0},
        },
        {
            "requirements": {
                "recall": 0.5,
                "precision": 0.5,
                "category_accuracy": 0.5,
                "disqualification_recall": None,
            },
            "rules": {"recall": 0.0, "precision": 0.0},
            "compliance": None,
        },
    ]
    totals = aggregate(cases)
    assert totals["requirement_recall"] == 0.75
    assert totals["disqualification_recall"] == 1.0
    assert totals["rule_recall"] == 0.5
    assert totals["compliance_accuracy"] == 1.0


def test_aggregate_tolerates_cases_without_rules() -> None:
    # `--no-rules` 时结果里没有 rules/compliance，宏平均不能 KeyError，也不能把 0 算进分母。
    cases = [
        {
            "requirements": {"recall": 1.0, "precision": 1.0, "category_accuracy": 1.0, "disqualification_recall": 1.0},
        },
        {
            "requirements": {"recall": 1.0, "precision": 1.0, "category_accuracy": 1.0, "disqualification_recall": 1.0},
        },
    ]

    totals = aggregate(cases)

    assert totals["rule_recall"] is None
    assert totals["rule_precision"] is None
    assert totals["compliance_accuracy"] is None
