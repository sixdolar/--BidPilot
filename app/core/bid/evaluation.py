"""标书模块的离线评测指标（纯函数，不依赖模型与数据库）。

评测目标不是"跑通"，而是回答三个可量化的问题：
1. 要求清单抽全了没有？——按"关键词全部命中"判定匹配，算召回/精确/分类准确；
2. 废标条款漏了没有？——废标召回单独统计，因为漏一条就直接出局；
3. 数值规则与合规判定对不对？——按 kind + 数值容差匹配，再拿 gold facts 复核结论。

匹配刻意用确定性关键词而不是 LLM 打分：同一份预测重复评测必须得到同一个分数，
否则无法判断"这次改动是否变好"。关键词太严/太松的取舍写在 eval/README.md。
"""

from __future__ import annotations

import re
from typing import Any

_PUNCT = re.compile(r"[\s\u3000，。、；：（）()【】\[\]《》\"'“”‘’·,.;:!?/\\|—–\-]+")


def normalize_text(text: str) -> str:
    """去掉空白与中英文标点并转小写，让"最高限价 486 万元"与"最高限价486万元"等价。"""
    return _PUNCT.sub("", str(text or "")).lower()


def hits_all(text: str, keywords: list[str]) -> bool:
    haystack = normalize_text(text)
    return bool(keywords) and all(normalize_text(word) in haystack for word in keywords)


def match_requirement(gold: dict[str, Any], pred: dict[str, Any]) -> bool:
    """gold 的 must_contain 全部出现在预测条目的标题+正文里即算命中。"""
    haystack = f"{pred.get('title') or ''}{pred.get('detail') or ''}"
    return hits_all(haystack, list(gold.get("must_contain") or []))


def score_requirements(gold_items: list[dict[str, Any]], pred_items: list[dict[str, Any]]) -> dict[str, Any]:
    """覆盖率式匹配：一条预测可以覆盖多条细粒度标注，反之亦然。

    召回看"每条标注是否被某条预测覆盖"，精确看"每条预测是否命中任意一条标注"——
    模型把"技术部分 20 分、实施方案 10 分"合并成一条时，不应同时扣召回和精确；
    同一信息被抽成两条时两条都算命中，多余但无关的条目才计入误抽。
    """
    matched_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = []
    missing: list[str] = []
    for gold in gold_items:
        for pred in pred_items:
            if match_requirement(gold, pred):
                matched_pairs.append((gold, pred))
                break
        else:
            missing.append(gold.get("label") or gold.get("id") or "?")

    matched_preds = {id(pred) for pred in pred_items if any(match_requirement(gold, pred) for gold in gold_items)}
    gold_total = len(gold_items)
    pred_total = len(pred_items)
    matched_total = len(matched_pairs)
    category_hits = sum(1 for gold, pred in matched_pairs if pred.get("category") == gold.get("category"))
    category_wrong = [
        {
            "label": gold.get("label") or gold.get("id"),
            "expected": gold.get("category"),
            "actual": pred.get("category"),
        }
        for gold, pred in matched_pairs
        if pred.get("category") != gold.get("category")
    ]
    disqualification_gold = [item for item in gold_items if item.get("category") == "disqualification"]
    disqualification_hits = sum(1 for gold, _pred in matched_pairs if gold.get("category") == "disqualification")
    extras = [
        f"{(pred.get('title') or '')[:28]}（{pred.get('category')}）"
        for pred in pred_items
        if id(pred) not in matched_preds
    ]
    return {
        "gold": gold_total,
        "pred": pred_total,
        "matched": matched_total,
        "recall": round(matched_total / gold_total, 4) if gold_total else 0.0,
        "precision": round(len(matched_preds) / pred_total, 4) if pred_total else 0.0,
        "category_accuracy": round(category_hits / matched_total, 4) if matched_total else 0.0,
        "disqualification_recall": (
            round(disqualification_hits / len(disqualification_gold), 4) if disqualification_gold else None
        ),
        "missing": missing,
        "extras": extras[:10],
        "category_wrong": category_wrong,
    }


def _value_matches(expected: float, actual: float, tolerance: float = 0.005) -> bool:
    return abs(expected - actual) <= max(0.01, abs(expected) * tolerance)


def score_rules(gold_rules: list[dict[str, Any]], pred_rules: list[dict[str, Any]]) -> dict[str, Any]:
    """按 (kind, value) 匹配，返回召回/精确与漏抽明细。

    不比较 operator：同一条"服务期 1 年"既可读成上限也可读成下限，方向错误会由
    compliance 判定准确率暴露；规则指标只看"有没有读到这个数"。
    """
    used: set[int] = set()
    matched = 0
    missing: list[str] = []
    for gold in gold_rules:
        for index, pred in enumerate(pred_rules):
            if index in used or pred.get("kind") != gold.get("kind"):
                continue
            if not _value_matches(float(gold.get("value") or 0), float(pred.get("value") or 0)):
                continue
            used.add(index)
            matched += 1
            break
        else:
            missing.append(f"{gold.get('kind')}={gold.get('value')}")
    return {
        "gold": len(gold_rules),
        "pred": len(pred_rules),
        "matched": matched,
        "recall": round(matched / len(gold_rules), 4) if gold_rules else 0.0,
        "precision": round(matched / len(pred_rules), 4) if pred_rules else 0.0,
        "missing": missing,
    }


def score_compliance(expected: dict[str, str], results: list[dict[str, Any]]) -> dict[str, Any]:
    """拿 gold facts 跑出的判定结果，与人工标注的期望状态逐项比较。"""
    actual: dict[str, str] = {}
    for item in results:
        kind = str(item.get("kind"))
        if kind and kind not in actual:
            actual[kind] = str(item.get("status"))
    wrong: list[str] = []
    correct = 0
    for kind, want in expected.items():
        got = actual.get(kind, "missing")
        if got == want:
            correct += 1
        else:
            wrong.append(f"{kind}: 期望 {want}，实际 {got}")
    total = len(expected)
    return {
        "total": total,
        "correct": correct,
        "accuracy": round(correct / total, 4) if total else 0.0,
        "wrong": wrong,
    }


def aggregate(case_results: list[dict[str, Any]]) -> dict[str, Any]:
    """宏平均，避免条数多的用例主导分数。"""
    keys = ("recall", "precision", "category_accuracy")
    summary: dict[str, Any] = {"cases": len(case_results)}
    for key in keys:
        values = [case["requirements"][key] for case in case_results]
        summary[f"requirement_{key}"] = round(sum(values) / len(values), 4) if values else 0.0
    disq = [
        case["requirements"]["disqualification_recall"]
        for case in case_results
        if case["requirements"].get("disqualification_recall") is not None
    ]
    summary["disqualification_recall"] = round(sum(disq) / len(disq), 4) if disq else None
    rule_cases = [case["rules"] for case in case_results if case.get("rules")]
    summary["rule_recall"] = (
        round(sum(item["recall"] for item in rule_cases) / len(rule_cases), 4) if rule_cases else None
    )
    summary["rule_precision"] = (
        round(sum(item["precision"] for item in rule_cases) / len(rule_cases), 4) if rule_cases else None
    )
    compliance = [case["compliance"]["accuracy"] for case in case_results if case.get("compliance")]
    summary["compliance_accuracy"] = round(sum(compliance) / len(compliance), 4) if compliance else None
    return summary
