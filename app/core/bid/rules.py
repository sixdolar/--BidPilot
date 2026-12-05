"""合规规则引擎：把招标文件里的硬约束抽成结构化规则，再用代码做确定性判定。

分工与资质自查一致：模型只负责"从原文里读出数值约束"（抽取），判定、比较、边界与
文案全部由代码完成。这样报价是否超限、工期是否超期这类问题可以给出可复核的结论，
而不是一句"模型认为满足"。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from app.config import Settings
from app.core.agent.llm import build_chat_model
from app.core.bid.constants import (
    FACT_LABELS,
    MAX_RULES,
    RULE_DEFAULT_OPERATORS,
    RULE_FACT_KEYS,
    RULE_KINDS,
    RULE_OPERATORS,
    RULE_UNITS,
)
from app.core.bid.extract import BidExtractionError, parse_model_output

logger = logging.getLogger(__name__)

RULE_STATUS_LABELS: dict[str, str] = {"pass": "通过", "fail": "不通过", "unknown": "待填写"}

# 规则只会藏在带这些词的条目里；把候选收敛到 24 条，避免真实标书几十条要求时提示词过长、
# 模型把注意力摊薄到无关条款上。
_RULE_HINTS = (
    "限价",
    "预算",
    "报价",
    "投标有效期",
    "有效期",
    "工期",
    "供货期",
    "服务期",
    "交货期",
    "交付期限",
    "质保",
    "保修",
    "维护期",
    "保证金",
)
MAX_RULE_CANDIDATES = 24


def _rule_candidates(requirements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    hits = [
        item
        for item in requirements
        if any(hint in f"{item.get('title') or ''}{item.get('detail') or ''}" for hint in _RULE_HINTS)
    ]
    # 废标条款优先：漏掉一条可能直接出局，其他类别按原顺序补齐。
    hits.sort(key=lambda item: 0 if item.get("category") == "disqualification" else 1)
    return hits[:MAX_RULE_CANDIDATES]


_OPERATOR_SYMBOLS = {"<=": "≤", ">=": "≥", "==": "="}

SYSTEM_PROMPT = """你是投标合规工程师。下面是从招标文件抽取的要求清单，请找出其中"可以用数值比较判定"的硬约束。
只输出一个 JSON 对象，不要解释、不要 Markdown 代码块。

JSON 结构：
{
  "rules": [
    {
      "requirement_id": "要求条目的 id",
      "kind": "price_limit | validity_days | duration_days | warranty_years | deposit_amount",
      "operator": "<=",
      "value": 4860000,
      "quote": "原文关键句，不超过 120 字"
    }
  ]
}

类型含义：
- price_limit：最高限价 / 预算上限 / 招标控制价（金额，单位元）；
- validity_days：投标有效期（天数）；
- duration_days：工期 / 交付期 / 服务期（日历日）；
- warranty_years：质保期 / 免费运维期（年）；
- deposit_amount：投标保证金（金额，单位元）。

规则：
1. 只抽取原文写出明确数字的约束，没有数字就不要输出这条；
2. 金额一律换算成"元"（例如 486 万元输出 4860000）；
3. operator 只能取 "<="、">="、"=="：上限类用 <=，下限类用 >=；
4. 一个要求最多对应一条规则；同一条要求有多种约束时，只保留最关键的数值；
5. 最多 20 条，按原文顺序输出；
6. duration_days 统一换算成"天"：原文写"1 年"按 365 天、"6 个月"按 180 天、"两年"按 730 天；
   warranty_years 保留"年"为单位（"3 年"输出 3，"24 个月"输出 2）。
7. 条款同时给出基础期限与可延长期限时（如"服务期 1 年，最多延长 1 年"），只取基础期限（365 天），
   不要把可延长期叠加进去。
8. 中文数字也要换算：如"一年"按 365 天、"十二个月"按 1 年、"九十天"按 90 天。
"""


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if number > 0 else None
    if isinstance(value, str):
        cleaned = value.replace(",", "").replace("，", "").strip()
        try:
            number = float(cleaned)
        except ValueError:
            return None
        return number if number > 0 else None
    return None


def normalize_rules(payload: dict[str, Any], known_ids: set[str]) -> list[dict[str, Any]]:
    """把模型输出收敛成固定结构：只保留已知要求、合法类型与正数，并按类型去重。"""
    items = payload.get("rules")
    items = items if isinstance(items, list) else []
    rules: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    seen_values: set[tuple[str, float]] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        requirement_id = str(item.get("requirement_id") or "").strip()
        if requirement_id not in known_ids:
            continue
        kind = str(item.get("kind") or "").strip()
        if kind not in RULE_KINDS:
            continue
        value = _as_number(item.get("value"))
        if value is None:
            continue
        # 金额口径兜底：模型若把"5 万元"写成 5（而不是 50000），按万元换算。
        # 阈值放在 1000 而不是 10 万：投标保证金常见 5 万元（50000 元），不能被误乘。
        if kind in {"price_limit", "deposit_amount"} and value <= 1_000:
            value *= 10_000
        operator = str(item.get("operator") or "").strip()
        if operator not in RULE_OPERATORS:
            operator = RULE_DEFAULT_OPERATORS[kind]
        # 同一约束可能被抽到不同要求条目下（如"废标：保证金"与"格式：保证金"），
        # 数值相同就没有必要在合规表里出现两行，按 (kind, value) 去重。
        value_key = (kind, round(value, 2))
        if (requirement_id, kind) in seen or value_key in seen_values:
            continue
        seen.add((requirement_id, kind))
        seen_values.add(value_key)
        rules.append(
            {
                "requirement_id": requirement_id,
                "kind": kind,
                "operator": operator,
                "value": round(value, 2),
                "unit": RULE_UNITS[kind],
                "quote": str(item.get("quote") or "").strip()[:300],
            }
        )
        if len(rules) >= MAX_RULES:
            break
    return rules


async def extract_rules(settings: Settings, requirements: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """从要求清单里抽取可判定的数值规则；未配置模型时返回空列表（不阻断主流程）。"""
    if not settings.llm_configured or not requirements:
        return []
    known_ids = {str(item["id"]) for item in requirements}
    candidates = _rule_candidates(requirements)
    compact = [
        {
            "id": item["id"],
            "category": item.get("category_label") or item.get("category"),
            "title": item.get("title"),
            "detail": str(item.get("detail") or "")[:300],
        }
        for item in candidates
    ]
    prompt = json.dumps(compact, ensure_ascii=False)
    model = build_chat_model(settings, streaming=False, temperature=0.0)
    try:
        response = await model.ainvoke([SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=prompt)])
    except Exception as exc:  # noqa: BLE001 - 网络/鉴权/限流统一转业务错误
        raise BidExtractionError(f"抽取合规规则失败：{exc}") from exc

    raw = response.content
    if isinstance(raw, list):
        raw = "".join(str(part.get("text", "")) for part in raw if isinstance(part, dict))
    elif not isinstance(raw, str):
        raw = str(raw)
    rules = normalize_rules(parse_model_output(raw), known_ids)
    return _merge_inferred(rules, infer_rules(candidates, known_ids))


_AMOUNT_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*(万元|万|元)")
_DAYS_RE = re.compile(r"([0-9]+)\s*(?:个)?(?:日历天|天|日)")
_YEARS_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*年")
_MONTHS_RE = re.compile(r"([0-9]+)\s*个月")

_CN_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_CN_UNITS_RE = re.compile(r"([一二两三四五六七八九十百]+)\s*(?:个)?\s*(日历天|天|日|个月|月|年)")


def _cn_to_int(token: str) -> int | None:
    """把"一年""十二个月"里的中文数字转成整数，供正则统一处理。"""
    if not token:
        return None
    total = 0
    current = 0
    for char in token:
        if char in _CN_DIGITS:
            current = _CN_DIGITS[char]
        elif char == "十":
            total += (current or 1) * 10
            current = 0
        elif char == "百":
            total += (current or 1) * 100
            current = 0
        else:
            return None
    return total + current


def _normalize_cn_units(text: str) -> str:
    """招标文件常写"服务期一年""质保期三年"，先转成阿拉伯数字再交给正则。"""

    def repl(match: re.Match[str]) -> str:
        value = _cn_to_int(match.group(1))
        if value is None:
            return match.group(0)
        unit = match.group(2)
        # "一个月"在数值解析里更稳定的写法是 "1 个月"。
        return f"{value}{unit}" if unit != "个月" else f"{value} 个月"

    return _CN_UNITS_RE.sub(repl, text)


def _first_number(pattern: re.Pattern[str], text: str) -> float | None:
    match = pattern.search(text)
    if match is None:
        return None
    try:
        return float(match.group(1))
    except (TypeError, ValueError):
        return None


def _duration_days(text: str) -> float | None:
    text = _normalize_cn_units(text)
    days = _first_number(_DAYS_RE, text)
    if days is not None:
        return days
    years = _first_number(_YEARS_RE, text)
    if years is not None:
        return years * 365
    months = _first_number(_MONTHS_RE, text)
    if months is not None:
        return months * 30
    return None


def _years_value(text: str) -> float | None:
    text = _normalize_cn_units(text)
    years = _first_number(_YEARS_RE, text)
    if years is not None:
        return years
    months = _first_number(_MONTHS_RE, text)
    if months is not None:
        return round(months / 12, 2)
    return None


_CN_MONEY_RE = re.compile(r"([一二两三四五六七八九十百]+)\s*(万元|万)")


def _money_yuan(text: str) -> float | None:
    def repl(match: re.Match[str]) -> str:
        value = _cn_to_int(match.group(1))
        if value is None:
            return match.group(0)
        return f"{value} {match.group(2)}"

    normalized = _CN_MONEY_RE.sub(repl, text)
    match = _AMOUNT_RE.search(normalized)
    if match is not None:
        value = float(match.group(1))
        return value * 10_000 if "万" in match.group(2) else value
    if "元" in normalized:
        plain = _first_number(re.compile(r"([0-9]+(?:\.[0-9]+)?)"), normalized)
        return plain
    return None


_DATE_RE = re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?")
_SEGMENT_SPLIT_RE = re.compile(r"[；;。\n]")


def _strip_dates(text: str) -> str:
    """去掉"2023 年 1 月 1 日"这类日期，避免把"1 日"误读成工期 1 天。"""
    return _DATE_RE.sub(" ", text)


def _segments_with(text: str, words: tuple[str, ...]) -> list[str]:
    clean = _strip_dates(text)
    return [segment for segment in _SEGMENT_SPLIT_RE.split(clean) if any(word in segment for word in words)]


def infer_rules(candidates: list[dict[str, Any]], known_ids: set[str]) -> list[dict[str, Any]]:
    """模型漏抽时的确定性兜底：用正则从候选条目里读数值，保证五类关键约束不丢。

    模型对"服务期为合同签订后1年"这类换算题不稳定（同一提示词多次运行结果不同），
    这里只兜底模型没给出的类型，冲突时仍以模型为准。
    """
    hints: tuple[tuple[str, tuple[str, ...], str, str], ...] = (
        ("price_limit", ("最高限价", "预算金额", "采购预算", "招标控制价", "预算"), "<=", "元"),
        ("duration_days", ("工期", "服务期", "供货期", "交货期", "交付期限"), "<=", "天"),
        ("validity_days", ("投标有效期", "有效期"), ">=", "天"),
        ("warranty_years", ("质保期", "质保", "保修期", "维护期"), ">=", "年"),
        ("deposit_amount", ("投标保证金", "保证金"), ">=", "元"),
    )
    extractors = {
        "price_limit": _money_yuan,
        "duration_days": _duration_days,
        "validity_days": _duration_days,
        "warranty_years": _years_value,
        "deposit_amount": _money_yuan,
    }
    found: list[dict[str, Any]] = []
    for kind, words, operator, unit in hints:
        extractor = extractors[kind]
        # 标题里就带提示词的条目更可能是"项目层面的约束"，优先于正文里顺带提到的情况
        # （例如"合同业绩 6 分：单份合同服务期限≥12 个月"讲的是历史业绩，不是本项目工期）。
        ordered = sorted(
            candidates,
            key=lambda item: 0 if any(word in str(item.get("title") or "") for word in words) else 1,
        )
        for item in ordered:
            requirement_id = str(item.get("id") or "")
            if requirement_id not in known_ids:
                continue
            text = f"{item.get('title') or ''} {item.get('detail') or ''}"
            segments = _segments_with(text, words)
            if not segments:
                continue
            if kind == "warranty_years" and ("到货" in text or "效期不低于" in text):
                # "质保期（到货有效期）12 个月"说的是试剂货架期，不是质保承诺。
                continue
            number = extractor(" ".join(segments))
            if number is None or number <= 0:
                continue
            found.append(
                {
                    "requirement_id": requirement_id,
                    "kind": kind,
                    "operator": operator,
                    "value": round(number, 2),
                    "unit": unit,
                    "quote": text.strip()[:300],
                }
            )
            break
    return found


def _merge_inferred(rules: list[dict[str, Any]], inferred: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """模型规则为主，正则兜底补缺；工期类冲突时以正则为准。

    模型对"服务期 1 年，最多延长 1 年"经常把两段相加（730 天），而正则只读标题里
    的基础期限（365 天）。工期属于确定值，这类数值冲突用正则覆盖，避免同一份文件
    两次评测给出不同的规则数。
    """
    by_kind = {rule["kind"]: rule for rule in inferred}
    merged: list[dict[str, Any]] = []
    for rule in rules:
        fallback = by_kind.get(rule["kind"])
        if rule["kind"] == "duration_days" and fallback and abs(float(rule["value"]) - float(fallback["value"])) >= 90:
            merged.append(fallback)
            continue
        merged.append(rule)
    kinds = {rule["kind"] for rule in merged}
    for rule in inferred:
        if rule["kind"] in kinds:
            continue
        merged.append(rule)
        kinds.add(rule["kind"])
    return merged


def clean_facts(payload: dict[str, Any]) -> dict[str, float]:
    """清洗投标信息：只保留认识的字段、正数，空字符串视为未填写。"""
    facts: dict[str, float] = {}
    for key in FACT_LABELS:
        value = payload.get(key)
        if value is None or value == "":
            continue
        number = _as_number(value)
        if number is not None:
            facts[key] = number
    return facts


def _fact_value(kind: str, facts: dict[str, float]) -> float | None:
    key = RULE_FACT_KEYS[kind]
    raw = facts.get(key)
    if raw is None:
        return None
    if kind in {"price_limit", "deposit_amount"}:
        return raw * 10_000  # 前端按万元填写，规则按元比较
    return raw


def _compare(actual: float, expected: float, operator: str) -> bool:
    if operator == "<=":
        return actual <= expected
    if operator == ">=":
        return actual >= expected
    return abs(actual - expected) <= max(0.01, abs(expected) * 0.001)


def _wan(value: float) -> str:
    return f"{value / 10_000:g} 万元"


def _display(kind: str, value: float) -> str:
    if kind in {"price_limit", "deposit_amount"}:
        return _wan(value)
    if kind == "warranty_years":
        return f"{value:g} 年"
    return f"{value:g} 天"


def _message(kind: str, status: str, actual: float | None, expected: float, operator: str) -> str:
    if actual is None:
        return f"尚未填写{FACT_LABELS[RULE_FACT_KEYS[kind]]}，无法判定"
    symbol = _OPERATOR_SYMBOLS[operator] if status == "pass" else ""
    if kind == "price_limit":
        if status == "pass":
            return f"报价 {_wan(actual)} {symbol} 最高限价 {_wan(expected)}"
        diff = _wan(max(0.0, actual - expected))
        return f"报价 {_wan(actual)} 超过最高限价 {_wan(expected)}，超出 {diff}"
    if kind == "duration_days":
        if status == "pass":
            return f"工期 {actual:g} 天 {symbol} 要求 {expected:g} 天"
        return f"工期 {actual:g} 天 超过要求 {expected:g} 天，超出 {actual - expected:g} 天"
    if kind == "validity_days":
        if status == "pass":
            return f"投标有效期 {actual:g} 天 {symbol} 要求 {expected:g} 天"
        return f"投标有效期 {actual:g} 天 不足 {expected:g} 天，差 {expected - actual:g} 天"
    if kind == "warranty_years":
        if status == "pass":
            return f"质保期 {actual:g} 年 {symbol} 要求 {expected:g} 年"
        return f"质保期 {actual:g} 年 不足 {expected:g} 年，差 {expected - actual:g} 年"
    if status == "pass":
        return f"投标保证金 {_wan(actual)} {symbol} 要求 {_wan(expected)}"
    return f"投标保证金 {_wan(actual)} 低于要求 {_wan(expected)}，差 {_wan(expected - actual)}"


def evaluate_rules(rules: list[dict[str, Any]], facts: dict[str, float]) -> list[dict[str, Any]]:
    """逐条比较规则与投标信息；纯函数，不依赖数据库和模型，方便单测。"""
    results: list[dict[str, Any]] = []
    for rule in rules:
        kind = rule["kind"]
        expected = float(rule["value"])
        actual = _fact_value(kind, facts)
        if actual is None:
            status = "unknown"
        else:
            status = "pass" if _compare(actual, expected, rule["operator"]) else "fail"
        results.append(
            {
                "id": rule.get("id", ""),
                "requirement_id": rule.get("requirement_id", ""),
                "requirement_title": rule.get("requirement_title", ""),
                "kind": kind,
                "kind_label": RULE_KINDS[kind],
                "operator": rule["operator"],
                "expected": expected,
                "expected_display": _display(kind, expected),
                "actual": actual,
                "actual_display": _display(kind, actual) if actual is not None else "",
                "unit": rule["unit"],
                "status": status,
                "status_label": RULE_STATUS_LABELS[status],
                "message": _message(kind, status, actual, expected, rule["operator"]),
                "quote": rule.get("quote", ""),
            }
        )
    order = {"fail": 0, "unknown": 1, "pass": 2}
    results.sort(key=lambda item: order[item["status"]])
    return results


def compliance_counts(results: list[dict[str, Any]]) -> dict[str, int]:
    counts = {status: sum(1 for item in results if item["status"] == status) for status in ("pass", "fail", "unknown")}
    counts["total"] = len(results)
    return counts


__all__ = [
    "RULE_STATUS_LABELS",
    "clean_facts",
    "compliance_counts",
    "evaluate_rules",
    "extract_rules",
    "normalize_rules",
]
