"""按人工整理的标注规格生成 real-00x 的 gold.json，并校验 must_contain 是否真的出现在正文。

实现说明：真实标书的标注是"关键条款子集"，不是全文逐条标注——生成前用 norm() 去掉空白
和标点后再匹配，避免 PDF 抽取时插入的换行让关键词对不上。

用法：python scripts/build_gold.py（需先跑 scripts/fetch_tenders.py 下载 PDF）
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TENDERS = ROOT / "data" / "real_tenders"
CASES = ROOT / "eval" / "cases"


def norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", text).lower()


SPECS: dict[str, dict] = {
    "real-001": {
        "title": "杭州国际旅行卫生保健中心 2026 年试剂耗材供货服务",
        "source": "公开招标文件（浙江省成套招标代理有限公司，CTZB-2026040051）",
        "file": "hangzhou-health",
        "requirements": [
            ("满足政府采购法第二十二条规定", "qualification", ["政府采购法", "第二十二条"]),
            ("未被列入失信被执行人等名单", "qualification", ["失信被执行人", "重大税收违法"]),
            ("不接受联合体投标", "qualification", ["不接受联合体投标"]),
            ("不允许转包、违法分包", "qualification", ["不允许转包"]),
            ("综合评分法，满分 100 分（商务技术 80、报价 20）", "scoring", ["综合评分法", "商务技术80分"]),
            ("报价分 20 分", "scoring", ["报价20分"]),
            ("不收取投标保证金", "format", ["不收取投标保证金"]),
            ("不收取履约保证金", "format", ["不收取履约保证金"]),
            ("投标文件递交截止 2026-04-24 09:30", "format", ["2026年04月24日", "09:30"]),
            (
                "投标文件有效期自投标截止起 90 天，否则投标无效",
                "disqualification",
                ["投标文件有效期", "90天", "投标无效"],
            ),
            ("报价涵盖范围不符合规定即投标无效", "disqualification", ["投标报价涵盖范围", "投标无效"]),
            ("不满足实质性要求条款的投标无效", "disqualification", ["实质性要求条款", "投标无效"]),
            ("服务期为合同签订后 1 年，最多延长 1 年", "other", ["服务期为合同签订后1年"]),
        ],
        "rules": [
            {"kind": "price_limit", "value": 870000, "operator": "<="},
            {"kind": "validity_days", "value": 90, "operator": ">="},
            {"kind": "duration_days", "value": 365, "operator": "<="},
        ],
        "facts": {"price_wan": 90, "validity_days": 90, "duration_days": 365},
        "compliance": {"price_limit": "fail", "validity_days": "pass", "duration_days": "pass"},
    },
    "real-002": {
        "title": "亳州市人民医院艾滋病防治项目第 1 包（货物类示范文本）",
        "source": "公开招标文件（合肥市政府采购示范文本，2026AFWHZ01537）",
        "file": "hefei-goods",
        "requirements": [
            ("满足政府采购法第二十二条规定", "qualification", ["政府采购法", "第二十二条"]),
            ("特定资格：医疗器械生产或经营资格", "qualification", ["医疗器械生产", "经营资格"]),
            ("本项目不接受联合体投标", "qualification", ["联合体投标"]),
            ("报价超过预算金额或最高限价即投标无效", "disqualification", ["最高限价", "投标无效"]),
            ("投标有效期不满足要求即投标无效", "disqualification", ["投标有效期不满足要求", "投标无效"]),
            ("不收取投标保证金", "format", ["不收取投标保证金"]),
            ("供货期限 365 日历天", "other", ["供货期限", "365日历天"]),
            ("试剂到货效期不低于 12 个月", "other", ["试剂有效期", "12个月"]),
            ("综合评分法", "scoring", ["综合评分法"]),
            ("投标截止时间", "format", ["投标截止时间"]),
        ],
        "rules": [
            {"kind": "price_limit", "value": 1000000, "operator": "<="},
            {"kind": "validity_days", "value": 120, "operator": ">="},
            {"kind": "duration_days", "value": 365, "operator": "<="},
        ],
        "facts": {"price_wan": 95, "validity_days": 120, "duration_days": 365},
        "compliance": {"price_limit": "pass", "validity_days": "pass", "duration_days": "pass"},
    },
    "real-003": {
        "title": "郑州市公安局中原分局物业服务项目",
        "source": "公开招标文件（郑州市公共资源交易中心）",
        "file": "zhengzhou-service",
        "requirements": [
            ("满足政府采购法第二十二条规定", "qualification", ["政府采购法", "第二十二条"]),
            ("本项目不接受联合体投标", "qualification", ["不接受联合体投标"]),
            ("投标有效期自开标之日起 90 日历天", "disqualification", ["投标有效期", "90日历天"]),
            ("综合评分法", "scoring", ["综合评分法"]),
            ("服务期限一年", "other", ["服务期限", "一年"]),
            ("投标报价超出投标限价或采购预算", "disqualification", ["投标报价超出招标文件规定的投标限价"]),
            ("投标文件未按要求签署盖章", "disqualification", ["签章"]),
            ("投标文件提交截止时间", "format", ["投标截止时间"]),
        ],
        "rules": [
            {"kind": "price_limit", "value": 1323846.72, "operator": "<="},
            {"kind": "validity_days", "value": 90, "operator": ">="},
            {"kind": "duration_days", "value": 365, "operator": "<="},
        ],
        "facts": {"price_wan": 140, "validity_days": 90, "duration_days": 365},
        "compliance": {"price_limit": "fail", "validity_days": "pass", "duration_days": "pass"},
    },
}


def main() -> int:
    problems = 0
    for case, spec in SPECS.items():
        src = TENDERS / f"{spec['file']}.txt"
        text = src.read_text(encoding="utf-8", errors="ignore")
        body = norm(text)
        reqs = []
        for label, category, keys in spec["requirements"]:
            missing = [k for k in keys if norm(k) not in body]
            if missing:
                problems += 1
                print(f"[{case}] 缺失关键词 {missing} ← {label}")
            reqs.append({"label": label, "category": category, "must_contain": keys})
        out_dir = CASES / case
        out_dir.mkdir(parents=True, exist_ok=True)
        article = text
        (out_dir / "tender.txt").write_text(article, encoding="utf-8")
        gold = {
            "title": spec["title"],
            "source": spec["source"],
            "requirements": reqs,
            "rules": spec["rules"],
            "facts": spec["facts"],
            "compliance": spec["compliance"],
        }
        (out_dir / "gold.json").write_text(json.dumps(gold, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[{case}] {len(reqs)} requirements, {len(spec['rules'])} rules, {len(article)} chars")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
