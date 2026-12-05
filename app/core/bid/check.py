"""资质自查与应答草稿：规则匹配打底，模型判断精修。

为什么不是"全交给模型"：
- 资质是否满足是可判定事实（有没有这张证、什么时候到期），规则匹配更稳定、可解释；
- 模型擅长处理"要求写得含糊、资质名称对不上"的灰区，所以只让它在这部分兜底；
- 过期资质即使模型判"满足"也必须降级为"待确认"——这类错误在投标里代价最大。

状态含义：
- satisfied 已满足：资质库里有明确对应且未过期的事实；
- missing   缺失：资质库里找不到任何对应事实；
- uncertain 待确认：找到相近但不确定，或已过期，需要人看一眼；
- manual    人工核对：废标、格式等程序性条款，不适合用资质库判断。
"""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from app.config import Settings
from app.core.agent.llm import build_chat_model
from app.core.bid.constants import (
    CHECK_STATUS_LABELS,
    MANUAL_CATEGORIES,
    MAX_CHECK_REQUIREMENTS,
)
from app.core.bid.extract import BidExtractionError, parse_model_output
from app.core.rag.store import Hit, format_hits

logger = logging.getLogger(__name__)

VALID_STATUSES = {"satisfied", "missing", "uncertain", "manual", "pending"}

# 规则匹配的两个门槛：高于 SATISFIED 认为命中，低于 UNCERTAIN 认为缺失
SATISFIED_SCORE = 0.50
UNCERTAIN_SCORE = 0.28

_LATIN_RE = re.compile(r"[a-z0-9][a-z0-9+.#_-]*")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def _tokens(text: str) -> set[str]:
    """拆成可比对的词元：英文按词，中文按二元组 + 短词整体。"""
    lowered = (text or "").lower()
    tokens = set(_LATIN_RE.findall(lowered))
    for run in _CJK_RE.findall(lowered):
        if len(run) <= 8:
            tokens.add(run)
        for index in range(max(len(run) - 1, 1)):
            tokens.add(run[index : index + 2])
    tokens.discard("")
    return tokens


def match_score(requirement_text: str, qualification_text: str) -> float:
    """要求文本与资质条目的相似度：覆盖资质词元的比例为主，精确率为辅。"""
    req = _tokens(requirement_text)
    qual = _tokens(qualification_text)
    if not req or not qual:
        return 0.0
    intersection = len(req & qual)
    coverage = intersection / len(qual)
    precision = intersection / len(req)
    return round(0.7 * coverage + 0.3 * precision, 3)


def _qualification_blob(row: dict[str, Any]) -> str:
    return " ".join(str(row.get(key) or "") for key in ("name", "level", "cert_no", "issuer", "holder", "notes"))


def is_expired(value: Any, today: date | None = None) -> bool:
    if not value:
        return False
    today = today or date.today()
    if isinstance(value, date):
        return value < today
    try:
        return date.fromisoformat(str(value)[:10]) < today
    except ValueError:
        return False


def rule_check(
    requirement: dict[str, Any],
    qualifications: list[dict[str, Any]],
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """纯规则自查：返回 status / reason / matched_name / confidence，另带 expired 辅助位。"""
    today = today or date.today()
    category = str(requirement.get("category") or "other")
    title = str(requirement.get("title") or "")
    detail = str(requirement.get("detail") or "")

    if category in MANUAL_CATEGORIES:
        return {
            "status": "manual",
            "reason": "程序性/否决性条款，需对照原件人工逐条核对（密封、签章、份数、截止时间等）",
            "matched_name": "",
            "confidence": None,
            "expired": False,
        }

    if not qualifications:
        return {
            "status": "missing" if category == "qualification" else "manual",
            "reason": "资质库为空：请先在「资质库」录入公司证书、业绩与人员信息，再重新自查",
            "matched_name": "",
            "confidence": None,
            "expired": False,
        }

    text = f"{title} {detail}"
    best: dict[str, Any] | None = None
    best_score = 0.0
    for row in qualifications:
        score = match_score(text, _qualification_blob(row))
        if score > best_score:
            best_score = score
            best = row
    if best is None or best_score <= 0.0:
        return {
            "status": "missing" if category == "qualification" else "manual",
            "reason": "资质库中未找到与要求匹配的证书、业绩或人员",
            "matched_name": "",
            "confidence": None,
            "expired": False,
        }

    name = str(best.get("name") or "")
    expired = is_expired(best.get("valid_until"), today)
    if best_score >= SATISFIED_SCORE:
        if expired:
            return {
                "status": "uncertain",
                "reason": f"匹配到「{name}」，但该资质有效期至 {str(best.get('valid_until'))[:10]}，已过期",
                "matched_name": name,
                "confidence": best_score,
                "expired": True,
            }
        certificate = f"，证书号 {best.get('cert_no')}" if best.get("cert_no") else ""
        return {
            "status": "satisfied",
            "reason": f"匹配资质「{name}」{certificate}",
            "matched_name": name,
            "confidence": best_score,
            "expired": False,
        }
    if best_score >= UNCERTAIN_SCORE:
        suffix = "（已过期）" if expired else ""
        return {
            "status": "uncertain",
            "reason": f"资质库中最接近的是「{name}」（匹配度 {best_score:.2f}）{suffix}，请人工确认",
            "matched_name": name,
            "confidence": best_score,
            "expired": expired,
        }
    if category == "scoring":
        return {
            "status": "manual",
            "reason": "评分项未匹配到资质事实，需在应答草稿中说明满足方式",
            "matched_name": name,
            "confidence": best_score,
            "expired": False,
        }
    return {
        "status": "missing",
        "reason": f"资质库中最接近的「{name}」匹配度仅 {best_score:.2f}，不足以证明满足",
        "matched_name": name,
        "confidence": best_score,
        "expired": False,
    }


CHECK_SYSTEM_PROMPT = """你是投标资格审核员。给出招标要求清单和投标人资质库，逐条判断投标人是否满足。
只输出一个 JSON 对象，不要 Markdown 代码块或解释文字。

JSON 结构（单行示意）：
{"results": [{"id": "要求 id", "status": "satisfied | missing | uncertain",
"matched": "命中的资质名称，没有则空字符串", "reason": "不超过 80 字的依据"}]}

判断规则：
1. 资质库是唯一事实来源。资质库里没有的证书、业绩、人员，一律判 missing，禁止假设投标人拥有。
2. 资质库条目的 valid_until 早于今天视为已过期，判 uncertain 并在 reason 写明到期时间。
3. 要求写得含糊、资质名称对不上但业务上接近，判 uncertain，让人复核。
4. 主观评分项（方案完整性、服务承诺等）无法用资质证明，判 uncertain。
5. 每条要求都要有结果；没有把握时宁可 uncertain，不要猜 satisfied。
"""


def _check_user_prompt(
    requirements: list[dict[str, Any]],
    qualifications: list[dict[str, Any]],
    today: date,
) -> str:
    req_lines = []
    for row in requirements:
        req_lines.append(
            f"- id={row['id']}｜{row.get('category_label') or row.get('category')}｜"
            f"{row.get('title')}｜{str(row.get('detail') or '')[:200]}"
        )
    qual_lines = []
    for index, row in enumerate(qualifications, start=1):
        valid = str(row.get("valid_until") or "未填")[:10]
        qual_lines.append(
            f"{index}. {row.get('name')}｜类别 {row.get('category_label') or row.get('category')}｜"
            f"等级 {row.get('level') or '无'}｜证书号 {row.get('cert_no') or '无'}｜"
            f"持有人 {row.get('holder') or '公司'}｜有效期至 {valid}｜备注 {str(row.get('notes') or '')[:80]}"
        )
    return (
        f"今天是 {today.isoformat()}。\n\n"
        "## 招标要求\n" + "\n".join(req_lines) + "\n\n"
        "## 投标人资质库\n" + ("\n".join(qual_lines) if qual_lines else "（空）") + "\n\n"
        "请逐条给出 JSON 结果。"
    )


async def llm_check(
    settings: Settings,
    requirements: list[dict[str, Any]],
    qualifications: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """一次调用批量判断；失败抛 BidExtractionError，由调用方回退到规则结果。"""
    model = build_chat_model(settings, streaming=False, temperature=0.0)
    try:
        response = await model.ainvoke(
            [
                SystemMessage(content=CHECK_SYSTEM_PROMPT),
                HumanMessage(content=_check_user_prompt(requirements, qualifications, date.today())),
            ]
        )
    except Exception as exc:  # noqa: BLE001 - 网络/鉴权错误统一转业务异常
        raise BidExtractionError(f"调用大模型自查失败：{exc}") from exc

    raw = response.content
    if isinstance(raw, list):
        raw = "".join(str(part.get("text", "")) for part in raw if isinstance(part, dict))
    elif not isinstance(raw, str):
        raw = str(raw)
    payload = parse_model_output(raw)
    items = payload.get("results")
    if not isinstance(items, list):
        raise BidExtractionError("模型自查结果缺少 results 数组")

    results: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        req_id = str(item.get("id") or "").strip()
        status = str(item.get("status") or "").strip()
        if not req_id or status not in {"satisfied", "missing", "uncertain"}:
            continue
        results[req_id] = {
            "status": status,
            "reason": str(item.get("reason") or "").strip()[:300],
            "matched_name": str(item.get("matched") or "").strip()[:200],
        }
    if not results:
        raise BidExtractionError("模型自查结果为空")
    return results


def merge_llm(base: dict[str, Any], llm: dict[str, Any] | None) -> dict[str, Any]:
    """模型结果覆盖规则结果，但保留两条硬约束：过期资质不能判满足、缺失名称可回填。"""
    if not llm:
        return base
    status = llm.get("status")
    if status not in {"satisfied", "missing", "uncertain"}:
        return base
    merged = dict(base)
    merged["status"] = status
    merged["reason"] = llm.get("reason") or base.get("reason") or ""
    if llm.get("matched_name"):
        merged["matched_name"] = llm["matched_name"]
    if status == "satisfied" and base.get("expired"):
        merged["status"] = "uncertain"
        reason = str(base.get("reason") or "资质已过期，需人工确认")
        merged["reason"] = reason if "过期" in reason else f"{reason}（资质已过期，需人工确认）"
    return merged


async def check_requirements(
    settings: Settings,
    requirements: list[dict[str, Any]],
    qualifications: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """规则打底 +（可选）模型精修，返回 requirement_id → 结果。"""
    results: dict[str, dict[str, Any]] = {row["id"]: rule_check(row, qualifications) for row in requirements}
    if not settings.llm_configured:
        return results

    candidates = [row for row in requirements if str(row.get("category")) not in MANUAL_CATEGORIES][
        :MAX_CHECK_REQUIREMENTS
    ]
    if not candidates:
        return results
    try:
        llm_results = await llm_check(settings, candidates, qualifications)
    except BidExtractionError as exc:
        logger.warning("模型自查失败，回退到规则结果：%s", exc)
        return results
    for req_id, llm in llm_results.items():
        if req_id in results:
            results[req_id] = merge_llm(results[req_id], llm)
    return results


DRAFT_SYSTEM_PROMPT = """你是投标文件撰写助手，负责把招标要求写成可放进技术标书的应答段落。
要求：
1. 只使用「知识库证据」和「投标人资质」里出现的事实；证据不足时以"待补充："开头，
   说明还需要什么材料；禁止编造案例、数字、客户名，也不要用"我方已具备/可提供"去承诺
   资质库与知识库中没有列明的证书、业绩或人员。
2. 引用证据时在句末标注编号，例如 [1]；多条证据分别标注 [1][2]。
3. 语言正式、简洁，200–400 字；分 2–3 段，不要 Markdown 标题和列表符号。
4. 不要复述招标原文，直接写"我方……"的应答口径。
5. 营业执照、财务报表、社保证明、验收报告这类常见材料，只要资质库和知识库没有列出，
   也一律写"待补充："，不要写成"我方已具备/可提供"，避免审标时对不上原件。
"""


async def generate_draft(
    settings: Settings,
    requirement: dict[str, Any],
    hits: list[Hit],
    matched_name: str,
) -> str:
    """为一条评分项/资格条件生成应答草稿，带证据编号。"""
    model = build_chat_model(settings, streaming=False, temperature=0.0)
    prompt = (
        f"招标要求：{requirement.get('title')}\n"
        f"原文：{str(requirement.get('detail') or '')[:600]}\n\n"
        f"投标人已具备的资质：{matched_name or '无匹配记录'}\n\n"
        f"知识库证据：\n{format_hits(hits)}\n\n"
        "请写回应段落。"
    )
    try:
        response = await model.ainvoke([SystemMessage(content=DRAFT_SYSTEM_PROMPT), HumanMessage(content=prompt)])
    except Exception as exc:  # noqa: BLE001
        raise BidExtractionError(f"生成应答草稿失败：{exc}") from exc
    raw = response.content
    if isinstance(raw, list):
        raw = "".join(str(part.get("text", "")) for part in raw if isinstance(part, dict))
    elif not isinstance(raw, str):
        raw = str(raw)
    text = raw.strip()
    if not text:
        raise BidExtractionError("模型返回了空的应答草稿")
    return text[:4000]


def status_label(status: str) -> str:
    return CHECK_STATUS_LABELS.get(status, status)


__all__ = [
    "CHECK_SYSTEM_PROMPT",
    "DRAFT_SYSTEM_PROMPT",
    "VALID_STATUSES",
    "check_requirements",
    "generate_draft",
    "llm_check",
    "match_score",
    "merge_llm",
    "rule_check",
    "status_label",
]
