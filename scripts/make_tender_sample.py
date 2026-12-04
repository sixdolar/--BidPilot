"""生成一份用于演示/测试的招标文件样例（docx）。

    python scripts/make_tender_sample.py

输出：data/tender_sample.docx（内容为虚构的政务云数据中台招标文件，含资格、评分、废标、格式与技术需求）。
"""

from __future__ import annotations

import sys
from pathlib import Path

from docx import Document
from docx.shared import Pt

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "tender_sample.docx"

SECTIONS: list[tuple[str, list[str]]] = [
    (
        "一、项目概况",
        [
            "项目名称：某市政务云数据中台建设项目（二期）",
            "采购人：某市大数据管理局",
            "预算金额：人民币 486 万元，最高限价 486 万元，超过最高限价的投标报价将被否决。",
            "项目工期：合同签订后 120 个日历日内完成系统上线试运行。",
        ],
    ),
    (
        "二、合格投标人资格要求",
        [
            "1. 具有独立承担民事责任的能力，提供有效的营业执照副本（经营范围须包含软件开发或信息系统集成）。",
            "2. 通过 ISO9001 质量管理体系认证、ISO27001 信息安全管理体系认证，证书须在有效期内。",
            "3. 具备 CMMI3 级及以上认证或信息系统建设和服务能力评估 CS3 级及以上证书。",
            "4. 近三年（2023 年 1 月 1 日至今）至少具有 2 个合同金额 300 万元以上的政务数据平台类项目业绩，"
            "提供合同关键页及验收证明。",
            "5. 拟派项目经理须具备 PMP 或信息系统项目管理师（高级）证书，且为本单位在职员工（提供近 6 个月社保证明）。",
            "6. 本项目不接受联合体投标，不允许分包转包。",
        ],
    ),
    (
        "三、评标办法（综合评分法）",
        [
            "技术部分 55 分：总体技术方案 20 分，数据治理与共享交换方案 15 分，"
            "项目团队配置 10 分，同类项目案例演示 10 分。",
            "商务部分 25 分：企业资质 10 分（ISO27001、CMMI3 各 3 分，CS3 级 4 分），"
            "类似业绩 10 分（每提供一个有效业绩得 2 分，最高 10 分），售后服务方案 5 分。",
            "价格部分 20 分：满足招标文件要求且投标价格最低的投标报价为评标基准价，"
            "其价格分为满分 20 分；其他投标人的价格分按公式计算。",
            "技术方案中须逐条响应第三章技术需求，标注“满足/偏离”，负偏离将按评分细则扣分。",
        ],
    ),
    (
        "四、废标条款",
        [
            "1. 投标文件未按招标文件要求密封、签署、盖章的。",
            "2. 投标报价超过最高限价 486 万元的。",
            "3. 不满足本文件第二章资格要求任意一条，或未提供相应证明材料的。",
            "4. 技术应答中实质性负偏离超过 3 项的。",
            "5. 未在投标截止时间前足额提交投标保证金人民币 5 万元的。",
            "6. 投标有效期为 90 日，投标文件中承诺有效期不足 90 日的。",
        ],
    ),
    (
        "五、投标文件格式与递交要求",
        [
            "投标文件正本 1 份、副本 4 份，采用 A4 纸胶装成册，逐页加盖投标人公章。",
            "投标文件须同时提交电子版（不可编辑 PDF）U 盘一份，与纸质文件一并密封递交。",
            "递交截止时间：2026 年 12 月 20 日 09:30（北京时间），逾期送达或不符合规定的投标文件恕不接受。",
            "开标地点：某市公共资源交易中心三楼第 2 开标室。",
        ],
    ),
    (
        "六、技术需求（摘要）",
        [
            "采用微服务架构，支持容器化部署，需完成与市政务云平台的对接。",
            "数据库、中间件、操作系统须选用信创目录内产品，并通过等保三级测评。",
            "数据中台需支持不少于 200 个数据源接入，日处理数据量不低于 5 亿条。",
            "提供 3 年免费运维服务，故障响应时间不超过 30 分钟。",
        ],
    ),
]


def build(out: Path = OUT) -> Path:
    """按固定内容生成样例招标文件，返回输出路径。"""
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "宋体"
    style.font.size = Pt(10.5)
    doc.add_heading("某市政务云数据中台建设项目（二期）公开招标文件", level=0)
    doc.add_paragraph("招标编号：ZB-2026-1204　　采购方式：公开招标")
    for title, lines in SECTIONS:
        doc.add_heading(title, level=1)
        for line in lines:
            doc.add_paragraph(line)
    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out)
    return out


def main() -> int:
    path = build()
    print(f"saved {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
