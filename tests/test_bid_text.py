"""长招标文件的章节选择：不能因为头部是格式模板就把评标办法截掉。"""

from __future__ import annotations

from app.core.bid.extract import select_relevant_text


def _section(heading: str, body: str) -> str:
    return f"{heading}\n{body}\n\n"


def test_short_text_is_returned_as_is() -> None:
    text = "第一章 招标公告\n预算 100 万元。\n"

    content, truncated = select_relevant_text(text, limit=1000)

    assert content == text
    assert truncated is False


def test_long_text_prefers_scoring_section_over_appendix_padding() -> None:
    padding = _section("第七章 投标文件格式", "（此处按要求填写）\n" * 200)
    scoring = _section(
        "第四章 评标办法及评分标准",
        "资格审查：投标人须提供营业执照。\n"
        "投标无效：未缴纳投标保证金的，投标无效。\n"
        "综合评分法：技术方案 40 分，报价 40 分，业绩 20 分。\n",
    )
    text = padding + scoring + padding

    content, truncated = select_relevant_text(text, limit=1200)

    assert truncated is True
    assert len(content) <= 1200
    assert "评标办法" in content
    assert "投标无效" in content


def test_long_text_always_keeps_announcement_and_foreword_table() -> None:
    announcement = _section("第一章 招标公告", "项目预算 87 万元，投标截止 2026 年 4 月 24 日 09:30。\n")
    foreword = _section("第二章 投标人须知前附表", "投标有效期 90 天；不收取投标保证金。\n")
    scoring = _section("第四章 评标办法", "评分：技术 60 分，报价 40 分。\n")
    appendix = _section("第七章 投标文件格式", "（格式）\n" * 500)
    text = announcement + foreword + scoring + appendix

    content, truncated = select_relevant_text(text, limit=1200)

    assert truncated is True
    assert "项目预算 87 万元" in content
    assert "投标人须知前附表" in content
    assert content.index("招标公告") < content.index("评标办法")


def test_long_text_keeps_original_order() -> None:
    first = _section("第一章 招标公告", "项目预算 486 万元，最高限价 486 万元。\n")
    middle = _section("第二章 投标人须知", "投标有效期 90 日，保证金 5 万元。\n")
    tail = _section("第九章 附件", "格式附件。\n" * 300)
    text = first + middle + tail + _section("第四章 评标办法", "评分：技术 50 分。\n")

    content, _ = select_relevant_text(text, limit=900)

    assert content.index("招标公告") < content.index("投标人须知")
