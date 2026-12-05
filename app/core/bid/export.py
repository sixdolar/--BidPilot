"""把标书项目导出为 Word 应答文件。

生成的是"人工复核底稿"，不是可直接递交的成品：
- 自查结论与草稿按条目附在正文里，方便逐条核对；
- 所有「待补充」单独汇总成清单，避免漏补材料；
- 文档里明确标注 AI 生成与生成时间，防止当作终稿使用。
"""

from __future__ import annotations

import io
from datetime import UTC, datetime
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from app.core.bid.constants import CATEGORY_LABELS, CHECK_STATUS_LABELS, FACT_LABELS
from app.core.timeutil import DEFAULT_TIMEZONE, resolve_timezone_or_fallback

FONT = "微软雅黑"
MUTED = RGBColor(0x5B, 0x63, 0x72)
ACCENT = RGBColor(0x1D, 0x4E, 0xD8)
STATUS_ORDER = ("missing", "uncertain", "satisfied", "manual")
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _style_font(
    target: Any, size: float | None = None, color: RGBColor | None = None, bold: bool | None = None
) -> None:
    target.font.name = FONT
    if size is not None:
        target.font.size = Pt(size)
    if color is not None:
        target.font.color.rgb = color
    if bold is not None:
        target.font.bold = bold
    rpr = target.element.get_or_add_rPr()
    fonts = rpr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rpr.append(fonts)
    fonts.set(qn("w:eastAsia"), FONT)
    fonts.set(qn("w:ascii"), FONT)
    fonts.set(qn("w:hAnsi"), FONT)


def _setup_styles(doc: Document) -> None:
    _style_font(doc.styles["Normal"], 10.5)
    _style_font(doc.styles["Title"], 24, ACCENT, True)
    for name, size in (("Heading 1", 15), ("Heading 2", 12.5), ("Heading 3", 11)):
        _style_font(doc.styles[name], size, RGBColor(0x14, 0x1B, 0x2D), True)


def _para(doc: Document, text: str, *, size: float = 10.5, color: RGBColor | None = None, bold: bool = False) -> None:
    paragraph = doc.add_paragraph()
    run = paragraph.add_run(text)
    _style_font(run, size, color, bold)


def _bullet(doc: Document, text: str) -> None:
    paragraph = doc.add_paragraph(style="List Bullet")
    run = paragraph.add_run(text)
    _style_font(run, 10.5)


def _cell(cell: Any, text: str, *, bold: bool = False, size: float = 9.5) -> None:
    cell.text = ""
    paragraph = cell.paragraphs[0]
    run = paragraph.add_run(text)
    _style_font(run, size, None, bold)


def _table(doc: Document, headers: list[str], rows: list[list[str]], widths: list[float] | None = None) -> Any:
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    for index, header in enumerate(headers):
        _cell(table.rows[0].cells[index], header, bold=True)
    header_tr = table.rows[0]._tr
    header_props = header_tr.get_or_add_trPr()
    repeat = OxmlElement("w:tblHeader")
    repeat.set(qn("w:val"), "true")
    header_props.append(repeat)
    for row in rows:
        cells = table.add_row().cells
        for index, value in enumerate(row):
            _cell(cells[index], value)
    if widths:
        for row in table.rows:
            for index, width in enumerate(widths):
                row.cells[index].width = Cm(width)
    return table


def _draft_paragraphs(draft: str) -> list[str]:
    return [block.strip() for block in draft.split("\n") if block.strip()]


def _find_todo(draft: str) -> list[str]:
    """从草稿里抽出以「待补充」开头的句子，供材料清单使用。"""
    todos: list[str] = []
    for block in _draft_paragraphs(draft):
        for sentence in block.replace("。", "。\n").split("\n"):
            text = sentence.strip()
            if text.startswith("待补充") or "待补充：" in text[:12]:
                todos.append(text)
    return todos


def _local_time(value: datetime) -> datetime:
    """生成时间统一显示为东八区，避免服务器用 UTC 时写进正式文件。"""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    zone, _ = resolve_timezone_or_fallback(DEFAULT_TIMEZONE)
    return value.astimezone(zone)


def _compliance_section(doc: Document, compliance: dict[str, Any] | None) -> None:
    """合规自检：规则引擎的确定性结论，先给统计再给逐条依据。"""
    results = (compliance or {}).get("results") or []
    facts = (compliance or {}).get("facts") or {}
    counts = (compliance or {}).get("counts") or {}
    if not results:
        _para(doc, "本项目未抽取到可判定的数值规则（最高限价、工期、有效期、质保期、保证金）。", color=MUTED)
        return
    _table(
        doc,
        ["通过", "不通过", "待填写"],
        [[str(counts.get("pass", 0)), str(counts.get("fail", 0)), str(counts.get("unknown", 0))]],
        widths=[5.0, 5.0, 5.0],
    )
    if facts:
        filled = "、".join(f"{FACT_LABELS[key]} {value:g}" for key, value in facts.items() if key in FACT_LABELS)
        _para(doc, f"已填写投标信息：{filled}", size=9, color=MUTED)
    else:
        _para(
            doc,
            "尚未填写投标信息，以下规则均无法判定；请在控制台「合规自检」中补充后重新导出。",
            size=9,
            color=MUTED,
        )
    rows = [
        [
            item["kind_label"],
            item["requirement_title"] or "—",
            item["status_label"],
            item["message"],
        ]
        for item in results
    ]
    _table(doc, ["规则", "对应要求", "结论", "判定说明"], rows, widths=[2.6, 4.4, 1.8, 6.2])


def build_tender_docx(
    *,
    project: Any,
    requirements: list[Any],
    checks: dict[str, Any],
    tenant_name: str,
    generated_at: datetime,
    compliance: dict[str, Any] | None = None,
) -> bytes:
    """组装 Word 文档，返回字节流（调用方直接作为附件响应）。"""
    doc = Document()
    _setup_styles(doc)
    for section in doc.sections:
        section.top_margin = Cm(2.2)
        section.bottom_margin = Cm(2.2)
        section.left_margin = Cm(2.4)
        section.right_margin = Cm(2.4)

    summary = dict(project.summary or {})
    generated_label = _local_time(generated_at).strftime("%Y-%m-%d %H:%M")
    counts = (summary.get("check") or {}).get("counts") or {}
    stats = {status: int(counts.get(status, 0)) for status in STATUS_ORDER}

    title = doc.add_paragraph(style="Title")
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = title.add_run(f"{project.name} 投标应答文件")
    _style_font(run, 24, ACCENT, True)
    subtitle = doc.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _style_font(subtitle.add_run("AI 辅助生成底稿 · 需人工复核后使用"), 10.5, MUTED)

    doc.add_paragraph()
    _para(
        doc,
        "本文档由「标航 BidPilot」基于上传的招标文件与公司资质库自动生成，"
        "用于整理应答思路与发现缺项。所有标注「待补充」「待确认」「人工核对」的内容，"
        "须由投标负责人补齐并核对原件后方可作为正式投标文件。",
        size=10,
        color=MUTED,
    )

    doc.add_heading("一、项目概览", level=1)
    _table(
        doc,
        ["项目", "内容"],
        [
            ["项目名称", project.name],
            ["投标人", tenant_name],
            ["采购人", str(summary.get("buyer") or "—")],
            ["预算 / 最高限价", str(summary.get("budget") or "—")],
            ["投标截止", str(summary.get("deadline") or "—")],
            ["要求条目", f"{len(requirements)} 条"],
            ["生成时间", generated_label],
            ["来源文件", project.filename or "—"],
        ],
        widths=[4.0, 11.0],
    )

    doc.add_heading("二、资格自查概览", level=1)
    if counts:
        _table(
            doc,
            ["已满足", "缺失", "待确认", "人工核对"],
            [[str(stats["satisfied"]), str(stats["missing"]), str(stats["uncertain"]), str(stats["manual"])]],
            widths=[3.75, 3.75, 3.75, 3.75],
        )
        _para(
            doc,
            "判定口径：资质库命中且在有效期内为「已满足」；未命中为「缺失」；"
            "命中但证据不足或证书过期转「待确认」；密封、签章、保证金等程序性条款一律「人工核对」。",
            size=9,
            color=MUTED,
        )
        for status in ("missing", "uncertain"):
            rows = [
                [
                    requirement.title,
                    CATEGORY_LABELS.get(requirement.category, "其他"),
                    (checks.get(requirement.id).reason if checks.get(requirement.id) else "") or "—",
                ]
                for requirement in requirements
                if checks.get(requirement.id) and checks[requirement.id].status == status
            ]
            if rows:
                doc.add_heading(f"{CHECK_STATUS_LABELS[status]}（{len(rows)} 条）", level=2)
                _table(doc, ["要求", "分类", "依据"], rows, widths=[5.0, 2.6, 7.4])
    else:
        _para(doc, "尚未执行资质自查。请先在控制台点击「资质自查」，再导出本文件。", color=MUTED)

    doc.add_heading("三、合规自检（规则引擎）", level=1)
    _compliance_section(doc, compliance)

    doc.add_heading("四、废标风险清单", level=1)
    risk_rows = [
        [
            str(index + 1),
            requirement.title,
            (requirement.detail or "").strip(),
            CHECK_STATUS_LABELS.get(checks[requirement.id].status, "未自查")
            if checks.get(requirement.id)
            else "未自查",
        ]
        for index, requirement in enumerate([item for item in requirements if item.category == "disqualification"])
    ]
    if risk_rows:
        _table(doc, ["序号", "条款", "原文", "当前状态"], risk_rows, widths=[1.2, 4.2, 7.6, 2.0])
        _para(doc, "废标条款为程序性/否决性条款，必须对照原件逐条核对，不能只依赖自查结论。", size=9, color=MUTED)
    else:
        _para(doc, "本项目未识别出废标条款。", color=MUTED)

    drafted = {
        requirement.id: checks[requirement.id].draft
        for requirement in requirements
        if checks.get(requirement.id) and checks[requirement.id].draft
    }

    doc.add_heading("五、技术应答（评分项）", level=1)
    scoring = [item for item in requirements if item.category == "scoring"]
    if not scoring:
        _para(doc, "本项目未识别出评分项。", color=MUTED)
    for requirement in scoring:
        doc.add_heading(f"{requirement.title}", level=3)
        _para(doc, (requirement.detail or "").strip(), size=9, color=MUTED)
        score_note = f"分值 {requirement.score:g}" if requirement.score else ""
        check = checks.get(requirement.id)
        if score_note or check:
            _para(doc, "；".join(filter(None, [score_note, check.reason if check else ""])), size=9, color=MUTED)
        draft = drafted.get(requirement.id, "")
        if draft:
            for block in _draft_paragraphs(draft):
                _para(doc, block)
        else:
            _para(doc, "待补充：本条尚未生成应答草稿。", color=RGBColor(0xB4, 0x53, 0x09))

    doc.add_heading("六、资格条件应答", level=1)
    qualifications = [item for item in requirements if item.category == "qualification"]
    if not qualifications:
        _para(doc, "本项目未识别出资格条件。", color=MUTED)
    for requirement in qualifications:
        check = checks.get(requirement.id)
        status = CHECK_STATUS_LABELS.get(check.status, "未自查") if check else "未自查"
        doc.add_heading(f"[{status}] {requirement.title}", level=3)
        _para(doc, (requirement.detail or "").strip(), size=9, color=MUTED)
        if check and check.matched_name:
            label = "命中资质" if check.status == "satisfied" else "最接近"
            _para(doc, f"{label}：{check.matched_name}", size=9, color=MUTED)
        draft = drafted.get(requirement.id, "")
        if draft:
            for block in _draft_paragraphs(draft):
                _para(doc, block)
        else:
            _para(doc, "待补充：本条尚未生成应答草稿。", color=RGBColor(0xB4, 0x53, 0x09))

    todo_map: dict[str, list[str]] = {}
    for requirement in requirements:
        for todo in _find_todo(drafted.get(requirement.id, "")):
            bucket = todo_map.setdefault(requirement.title, [])
            if todo not in bucket:
                bucket.append(todo)
    doc.add_heading("七、待补充材料清单", level=1)
    if todo_map:
        _table(
            doc,
            ["对应要求", "待补充内容"],
            [[title, "\n".join(items)] for title, items in todo_map.items()],
            widths=[5.0, 10.0],
        )
    else:
        _para(doc, "草稿中未发现「待补充」标记。仍建议人工核对证书原件与财务材料。", color=MUTED)

    doc.add_heading("八、使用说明", level=1)
    for line in (
        "本文件是应答底稿：条目、自查结论与草稿均需投标负责人逐条核对。",
        "证书、业绩、财务数据必须与原件一致；草稿里的数字与承诺在递交前需法务/商务确认。",
        "废标条款不能依赖自动判定，须按第 4 节清单逐条人工确认。",
        f"生成工具：标航 BidPilot · {generated_label}",
    ):
        _bullet(doc, line)

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


__all__ = ["build_tender_docx", "DOCX_MIME"]
