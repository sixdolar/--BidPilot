"""招标文件解析：二进制 → 纯文本 → LLM 结构化抽取 → 规范化条目。

设计取舍：
- 不做 OCR：扫描件（图片型 PDF）抽不出文字时直接报错，请用户提供电子版；
- 单次调用而非分块合并：MVP 先限制在 24000 字符，长文档截断并在 summary 里标记，
  后续可改为"按章节分块抽取 + 去重合并"；
- 只做要求提取，不生成应答——生成放在下一步，避免一次调用承担太多目标。
"""

from __future__ import annotations

import io
import json
import logging
import re
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from app.config import Settings
from app.core.agent.llm import build_chat_model
from app.core.bid.constants import (
    CATEGORY_LABELS,
    MAX_REQUIREMENTS,
    MAX_TEXT_CHARS,
    MIN_TEXT_CHARS,
)

logger = logging.getLogger(__name__)

SUPPORTED_SUFFIXES = {".pdf", ".docx", ".txt", ".md", ".csv", ".json"}


class BidFileError(ValueError):
    """文件本身不可用：类型不支持、解析失败、扫描件。"""


class BidExtractionError(RuntimeError):
    """调用模型或解析模型输出失败。"""


def extract_text(filename: str, data: bytes) -> str:
    """把上传的招标文件转成纯文本；失败抛 BidFileError。"""
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise BidFileError(f"不支持的文件类型：{suffix or '未知'}，请上传 PDF / Word / txt")
    if not data:
        raise BidFileError("文件为空")
    try:
        if suffix == ".pdf":
            text = _pdf_text(data)
        elif suffix == ".docx":
            text = _docx_text(data)
        else:
            text = _decode(data)
    except BidFileError:
        raise
    except Exception as exc:  # noqa: BLE001 - 第三方解析库异常统一转成可读错误
        raise BidFileError(f"文件解析失败：{exc}") from exc

    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    text = text.strip()
    if len(text) < MIN_TEXT_CHARS:
        raise BidFileError("未能提取到有效文本（可能是扫描件或空文件），请上传可复制的电子版")
    return text


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - 依赖缺失时的兜底提示
        raise BidFileError("服务端缺少 PDF 解析依赖 pypdf，请重新安装依赖") from exc
    reader = PdfReader(io.BytesIO(data))
    pages: list[str] = []
    for index, page in enumerate(reader.pages, start=1):
        try:
            content = page.extract_text() or ""
        except Exception:  # noqa: BLE001 - 单页解析失败不影响其他页
            content = ""
        if content.strip():
            pages.append(f"【第 {index} 页】\n{content.strip()}")
    return "\n\n".join(pages)


def _docx_text(data: bytes) -> str:
    try:
        from docx import Document
    except ImportError as exc:  # pragma: no cover
        raise BidFileError("服务端缺少 Word 解析依赖 python-docx，请重新安装依赖") from exc
    document = Document(io.BytesIO(data))
    parts = [paragraph.text.strip() for paragraph in document.paragraphs if paragraph.text.strip()]
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                parts.append(" | ".join(cells))
    return "\n".join(parts)


_HEADING_RE = re.compile(
    r"(?m)^[ \t]*(?:第[一二三四五六七八九十百]+[章节部分]"
    r"|[一二三四五六七八九十]+、|（[一二三四五六七八九十]+）|附件\s*\d+)"
)
_SECTION_WEIGHTS: tuple[tuple[tuple[str, ...], int], ...] = (
    (("项目基本情况", "预算金额", "采购预算", "最高限价", "预算金额（元）"), 10),
    (("资格审查", "投标人资格", "申请人的资格", "资格要求", "特定资格"), 6),
    (("评标", "评审", "评分"), 6),
    (("投标无效", "废标", "否决", "无效投标", "拒绝其投标"), 6),
    (("保证金", "投标有效期"), 4),
    (("投标文件格式", "递交", "截止时间", "密封", "签章", "份数"), 3),
    (("采购需求", "技术参数", "服务要求", "技术规格"), 2),
)


def _split_sections(text: str) -> list[str]:
    """按"第X章 / 一、 / （一） / 附件N"把长文切成章节，保留标题行。"""
    starts = [match.start() for match in _HEADING_RE.finditer(text)]
    if not starts:
        return [text]
    sections: list[str] = []
    if starts[0] > 0:
        sections.append(text[: starts[0]])
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(text)
        sections.append(text[start:end])
    return sections


def _section_score(section: str) -> int:
    return sum(weight for keywords, weight in _SECTION_WEIGHTS if any(word in section for word in keywords))


def select_relevant_text(text: str, limit: int = MAX_TEXT_CHARS) -> tuple[str, bool]:
    """超长招标文件不按头部硬截断，而是优先保留资格/评标/废标/须知等关键章节。

    真实标书 4–8 万字符很常见，评标办法往往在 2 万字之后；直接 `text[:24000]`
    会把最关键的部分丢掉。这里按章节打分，取分高的章节直到预算用完，最后按原文顺序拼接。
    公告/投标邀请/须知前附表强制保留：预算、截止时间、保证金往往只写在这些短章节里。
    返回 `(content, truncated)`。
    """
    if len(text) <= limit:
        return text, False
    sections = _split_sections(text)
    # 首个章节通常是封面/公告；太长说明它本身就是模板正文，不能无条件保留。
    mandatory: list[int] = [0] if sections and len(sections[0]) <= 1_500 else []
    for index, section in enumerate(sections):
        if index == 0:
            continue
        head = section[:120]
        short_fact = any(word in head for word in ("预算金额", "最高限价", "项目基本情况"))
        if (short_fact and len(section) <= 1_500) or (
            any(word in head for word in ("前附表", "公告", "投标邀请")) and len(section) <= 6_000
        ):
            mandatory.append(index)
    mandatory_set = set(mandatory)

    picked: list[tuple[int, str]] = []
    remaining = limit
    for index in mandatory:
        section = sections[index]
        piece = section if len(section) <= remaining else section[:remaining]
        picked.append((index, piece))
        remaining -= len(piece)

    scored = sorted(
        ((index, section) for index, section in enumerate(sections) if index not in mandatory_set),
        key=lambda item: (-_section_score(item[1]), item[0]),
    )
    for index, section in scored:
        if remaining <= 0:
            break
        piece = section if len(section) <= remaining else section[:remaining]
        picked.append((index, piece))
        remaining -= len(piece)
    picked.sort(key=lambda item: item[0])
    return "".join(piece for _, piece in picked), True


SYSTEM_PROMPT = """你是资深投标经理，擅长把招标文件拆成"必须逐条响应的硬性要求"。
只输出一个 JSON 对象，不要输出解释、Markdown 代码块或多余文字。

JSON 结构：
{
  "summary": {"project_name": "", "buyer": "", "budget": "", "deadline": "", "notes": ""},
  "requirements": [
    {
      "category": "qualification | scoring | disqualification | format | other",
      "title": "不超过 30 字的短标题",
      "detail": "原文关键句，不超过 200 字",
      "mandatory": true,
      "section": "条款号或章节名",
      "page": 1,
      "score": null
    }
  ]
}

分类含义：
- qualification：投标人资格条件（资质证书、业绩、人员、财务、信用）；
  资格条件即使后文写"不满足按无效处理"，本条仍归 qualification；
- scoring：评分办法、技术参数、商务条款里"满足得几分"的条目；
- disqualification：本条本身构成"废标 / 无效投标 / 否决投标 / 资格审查不通过"的判定条件；
- format：投标文件的格式、签字盖章、份数、密封、递交时间与地点；投标截止时间、开标时间归 format；
- other：工期、交货期、服务期、质保期、付款方式等其他必须响应的承诺。

判断分类看条款语义，不要看它出现在哪一章：废标章节里也会写工期、服务期、保证金金额，
这些条目本身只是承诺，应归 other 或 format；只有"不满足某条件即废标"的判定句才归 disqualification。
保证金：写明"未提交即废标"的归 disqualification，只写金额与缴纳方式的归 format。

规则：
1. 只提取文件中明确写出的内容，禁止推测、补全或虚构；detail 尽量保留原文关键句。
2. 最多 80 条，按重要程度排序：废标条款在前，其次资格条件、评分办法、格式要求。
3. mandatory 只在"不满足会导致废标或资格审查不通过"时为 true；评分项即使重要也填 false。
4. section 填条款号或章节名（如"第三章 2.1"）；page 填页码；不确定就填 "" 和 null。
5. scoring 类把该项分值填进 score（数字），其他类别填 null。
6. 同一要求只出现一次，不要换个说法重复输出。
7. 文本可能被截断：只根据给出的内容提取，不要提及"截断"或"不完整"。
8. 预算金额、最高限价、工期/服务期、投标有效期、质保期、投标保证金这类"项目层面数值条款"也要单独成条
   （category 按语义填 other/format/disqualification），不要只写在 summary 里。
"""


def _user_prompt(text: str) -> str:
    return f"以下是招标文件内容：\n\n{text}\n\n请按要求输出 JSON。"


def parse_model_output(raw: str) -> dict[str, Any]:
    """从模型输出里截出 JSON 对象；允许模型多说了几句或包了代码块。"""
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise BidExtractionError("模型没有返回 JSON 对象")
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise BidExtractionError(f"模型返回的 JSON 无法解析：{exc}") from exc
    if not isinstance(payload, dict):
        raise BidExtractionError("模型返回的 JSON 不是对象")
    return payload


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "yes", "1", "是"}
    return bool(value)


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 9999 else None
    if isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
        return number if 1 <= number <= 9999 else None
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        match = re.search(r"\d+(?:\.\d+)?", value)
        if match:
            return float(match.group())
    return None


_DISQUALIFY_HINTS = ("废标", "否决", "投标无效", "无效投标", "不予受理", "拒绝其投标")


def _signature(text: str) -> str:
    """去掉空白与标点后的指纹，用于识别模型重复输出的同一条要求。"""
    return re.sub(r"[\s\W_]+", "", text)[:80]


def _find_duplicate(seen: dict[str, dict[str, Any]], signature: str) -> dict[str, Any] | None:
    """同一句话换个说法重复输出时，用包含关系兜底识别。"""
    if not signature:
        return None
    exact = seen.get(signature)
    if exact is not None:
        return exact
    for key, record in seen.items():
        if len(key) >= 12 and (key.startswith(signature) or signature.startswith(key)):
            return record
    return None


def normalize_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把模型输出收敛成固定结构，过滤脏数据，并补齐统计信息。

    除容错外还做两件业务修正：含"废标/否决"等字样的条目一律归为废标条款且必选；
    正文指纹相同的要求只保留一条，避免同一句话在多个分类里重复出现。
    """
    summary_raw = payload.get("summary")
    summary_raw = summary_raw if isinstance(summary_raw, dict) else {}
    summary: dict[str, Any] = {
        key: str(summary_raw.get(key) or "").strip()[:200]
        for key in ("project_name", "buyer", "budget", "deadline", "notes")
    }

    items_raw = payload.get("requirements")
    items_raw = items_raw if isinstance(items_raw, list) else []
    requirements: list[dict[str, Any]] = []
    seen: dict[str, dict[str, Any]] = {}
    for item in items_raw[:MAX_REQUIREMENTS]:
        if not isinstance(item, dict):
            continue
        detail = str(item.get("detail") or item.get("text") or "").strip()[:2000]
        title = str(item.get("title") or "").strip()[:200] or detail[:30]
        if not title and not detail:
            continue
        category = str(item.get("category") or "other").strip()
        if category not in CATEGORY_LABELS:
            category = "other"
        if category != "disqualification" and any(hint in f"{title}{detail}" for hint in _DISQUALIFY_HINTS):
            category = "disqualification"
        mandatory = True if category == "disqualification" else _as_bool(item.get("mandatory"))
        if category == "scoring":
            mandatory = False
        signature = _signature(detail or title)
        duplicate = _find_duplicate(seen, signature)
        if duplicate is not None:
            duplicate["mandatory"] = duplicate["mandatory"] or mandatory
            if duplicate["category"] == "other" and category != "other":
                duplicate["category"] = category
            continue
        record = {
            "category": category,
            "title": title or "未命名要求",
            "detail": detail,
            "mandatory": mandatory,
            "section": str(item.get("section") or "").strip()[:120],
            "page": _as_int(item.get("page")),
            "score": _as_float(item.get("score")) if category == "scoring" else None,
            "ordinal": len(requirements),
        }
        if signature:
            seen[signature] = record
        requirements.append(record)

    summary["counts"] = {
        "total": len(requirements),
        **{category: sum(1 for item in requirements if item["category"] == category) for category in CATEGORY_LABELS},
    }
    summary["mandatory"] = sum(1 for item in requirements if item["mandatory"])
    return summary, requirements


async def extract_requirements(settings: Settings, text: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """调用大模型抽取要求清单；未配置模型或输出不可用时抛 BidExtractionError。"""
    if not settings.llm_configured:
        raise BidExtractionError("未配置 LLM_API_KEY，无法解析招标文件；请在 .env 中填入密钥后重启服务")

    content, truncated = select_relevant_text(text)
    model = build_chat_model(settings, streaming=False, temperature=0.0)
    try:
        response = await model.ainvoke(
            [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=_user_prompt(content))]
        )
    except Exception as exc:  # noqa: BLE001 - 网络/鉴权/限流都统一转成业务错误
        raise BidExtractionError(f"调用大模型失败：{exc}") from exc

    raw = response.content
    if isinstance(raw, list):
        raw = "".join(str(part.get("text", "")) for part in raw if isinstance(part, dict))
    elif not isinstance(raw, str):
        raw = str(raw)

    summary, requirements = normalize_payload(parse_model_output(raw))
    if not requirements:
        raise BidExtractionError("模型没有抽取到任何要求条目，请检查文件内容或更换模型")

    summary["source_chars"] = len(text)
    summary["truncated"] = truncated
    logger.info("招标文件抽取完成：chars=%s truncated=%s requirements=%s", len(text), truncated, len(requirements))
    return summary, requirements
