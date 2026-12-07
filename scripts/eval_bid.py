"""标书抽取离线评测：跑 gold 用例 → 算指标 → 输出 JSON 与 Markdown 报告。

用法：
    python scripts/eval_bid.py                     # 跑 eval/cases 下全部用例
    python scripts/eval_bid.py --limit 1           # 只跑第一个（调试用）
    python scripts/eval_bid.py --no-rules          # 只评要求抽取，跳过规则与合规

新增真实标书：在 eval/cases/ 下建一个目录，放 tender.pdf/docx/txt 与 gold.json，
格式见 eval/README.md。评测会调用真实模型，注意费用与耗时。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.core.bid.constants import CATEGORY_LABELS  # noqa: E402
from app.core.bid.evaluation import (  # noqa: E402
    aggregate,
    score_compliance,
    score_requirements,
    score_rules,
)
from app.core.bid.extract import BidExtractionError, extract_requirements, extract_text  # noqa: E402
from app.core.bid.rules import evaluate_rules, extract_rules  # noqa: E402

TENDER_SUFFIXES = (".txt", ".md", ".pdf", ".docx")


def load_cases(base: Path) -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    # 允许直接指向单个用例目录（方便定位一条漏抽），也允许指向 cases 根目录。
    paths = [base / "gold.json"] if (base / "gold.json").exists() else sorted(base.glob("*/gold.json"))
    for gold_path in paths:
        folder = gold_path.parent
        tender = next(
            (folder / f"tender{suffix}" for suffix in TENDER_SUFFIXES if (folder / f"tender{suffix}").exists()), None
        )
        if tender is None:
            raise SystemExit(f"{folder} 缺少 tender.txt/.md/.pdf/.docx")
        gold = json.loads(gold_path.read_text(encoding="utf-8"))
        cases.append({"id": folder.name, "folder": folder, "tender": tender, "gold": gold})
    if not cases:
        raise SystemExit(f"{base} 下没有任何用例（需要 */gold.json）")
    return cases


async def run_case(settings: Any, case: dict[str, Any], with_rules: bool) -> dict[str, Any]:
    gold = case["gold"]
    tender: Path = case["tender"]
    text = extract_text(tender.name, tender.read_bytes())
    started = datetime.now(UTC)
    summary, requirements = await extract_requirements(settings, text)
    for index, item in enumerate(requirements):
        item["id"] = f"r{index + 1}"
        item["category_label"] = CATEGORY_LABELS.get(str(item["category"]), item["category"])

    result: dict[str, Any] = {
        "id": case["id"],
        "title": gold.get("title") or case["id"],
        "source": gold.get("source") or "unknown",
        "text_chars": len(text),
        "requirements": score_requirements(list(gold.get("requirements") or []), requirements),
        "pred_requirement_count": len(requirements),
        "predictions": [
            {"title": str(item.get("title") or "")[:60], "category": item.get("category")} for item in requirements
        ],
        "summary": summary,
    }

    if with_rules:
        rules = await extract_rules(settings, requirements)
        result["rules"] = score_rules(list(gold.get("rules") or []), rules)
        result["pred_rules"] = [
            {"kind": item["kind"], "value": item["value"], "unit": item.get("unit"), "quote": item.get("quote", "")}
            for item in rules
        ]
        result["pred_rule_count"] = len(rules)
        facts = gold.get("facts") or {}
        expected = gold.get("compliance") or {}
        if facts and expected:
            evaluated = evaluate_rules(rules, facts)
            result["compliance"] = score_compliance(expected, evaluated)
            result["compliance_detail"] = [
                {"kind": item["kind"], "status": item["status"], "message": item["message"]} for item in evaluated
            ]
        else:
            result["compliance"] = None

    result["elapsed_s"] = round((datetime.now(UTC) - started).total_seconds(), 1)
    return result


def render_markdown(settings: Any, results: list[dict[str, Any]], totals: dict[str, Any]) -> str:
    model = getattr(settings, "llm_model", "unknown")
    failed = [item for item in results if item.get("error")]
    ok = len(results) - len(failed)
    lines = [
        "# 标书抽取评测报告",
        "",
        f"- 生成时间：{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}",
        f"- 模型：`{model}`",
        f"- 用例：{len(results)} 个（成功 {ok} / 失败 {len(failed)}；失败按 0 分计入汇总）",
        "- 数据：`eval/cases/` 下 seed-* 为合成样例，real-* 为公开招标文件节选",
        "",
        "## 汇总（宏平均）",
        "",
        "| 指标 | 数值 |",
        "| --- | --- |",
        f"| 要求召回 | {totals['requirement_recall']:.1%} |",
        f"| 要求精确 | {totals['requirement_precision']:.1%} |",
        f"| 分类准确 | {totals['requirement_category_accuracy']:.1%} |",
        f"| 废标条款召回 | {_pct(totals.get('disqualification_recall'))} |",
        f"| 数值规则召回 | {_pct(totals.get('rule_recall'))} |",
        f"| 数值规则精确 | {_pct(totals.get('rule_precision'))} |",
        f"| 合规判定准确 | {_pct(totals.get('compliance_accuracy'))} |",
        "",
        "## 分用例",
        "",
        "| 用例 | 要求(预测/标注) | 召回 | 精确 | 分类准确 | 废标召回 | 规则召回 | 合规判定 | 耗时 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in results:
        req = item["requirements"]
        rule = item.get("rules") or {}
        comp = item.get("compliance") or {}
        lines.append(
            f"| {item['title']} | {item['pred_requirement_count']}/{req['gold']} | {req['recall']:.0%} | "
            f"{req['precision']:.0%} | {req['category_accuracy']:.0%} | {_pct(req.get('disqualification_recall'))} | "
            f"{_pct(rule.get('recall'))} | {_pct(comp.get('accuracy'))} | {item['elapsed_s']}s |"
        )

    if failed:
        lines += ["", "## 失败用例", ""]
        for item in failed:
            lines.append(f"- **{item['title']}**：{item['error']}")

    details = [item for item in results if item["requirements"]["missing"] or item["requirements"]["extras"]]
    if details:
        lines += ["", "## 漏抽与误抽", ""]
        for item in details:
            req = item["requirements"]
            if req["missing"]:
                lines.append(f"- **{item['title']} 漏抽**：{'、'.join(req['missing'])}")
            if req["extras"]:
                lines.append(f"- **{item['title']} 误抽**：{'、'.join(req['extras'])}")

    category_issues = [item for item in results if item["requirements"].get("category_wrong")]
    if category_issues:
        lines += ["", "## 分类偏差", ""]
        for item in category_issues:
            pairs = "；".join(
                f"{pair['label']}（应为 {pair['expected']}，实际 {pair['actual']}）"
                for pair in item["requirements"]["category_wrong"]
            )
            lines.append(f"- **{item['title']}**：{pairs}")

    wrong = [
        item
        for item in results
        if (item.get("rules") or {}).get("missing") or (item.get("compliance") or {}).get("wrong")
    ]
    if wrong:
        lines += ["", "## 规则与判定偏差", ""]
        for item in wrong:
            rule = item.get("rules") or {}
            comp = item.get("compliance") or {}
            if rule.get("missing"):
                lines.append(f"- **{item['title']} 漏抽规则**：{'、'.join(rule['missing'])}")
            if comp.get("wrong"):
                lines.append(f"- **{item['title']} 判定偏差**：{'；'.join(comp['wrong'])}")

    lines += [
        "",
        "## 怎么读这份报告",
        "",
        "- **先看废标召回**：漏掉一条废标条款的代价远大于多抽十条无关要求，宁多勿漏；",
        "- **再看分类准确**：分类错了会让人在错误的清单里找依据，比漏抽更难发现；",
        "- **规则与合规是确定性判定**，这里的分低说明抽取阶段丢了数值，而不是比较逻辑有问题；",
        "- 用例数量少时宏平均波动大，加真实标书比反复调提示词更有意义。",
        "",
    ]
    return "\n".join(lines)


def _pct(value: Any) -> str:
    return "—" if value is None else f"{value:.1%}"


async def main() -> int:
    parser = argparse.ArgumentParser(description="标书抽取离线评测")
    parser.add_argument("--cases", default=str(ROOT / "eval" / "cases"))
    parser.add_argument("--out-dir", default=str(ROOT / "eval" / "reports"))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--no-rules", action="store_true", help="跳过数值规则与合规判定")
    args = parser.parse_args()

    settings = get_settings()
    if not settings.llm_configured:
        raise SystemExit("未配置 LLM_API_KEY，评测需要真实模型；请在 .env 中填入密钥")

    cases = load_cases(Path(args.cases))
    if args.limit > 0:
        cases = cases[: args.limit]

    results: list[dict[str, Any]] = []
    for index, case in enumerate(cases, 1):
        print(f"[{index}/{len(cases)}] {case['id']} …", flush=True)
        try:
            result = await run_case(settings, case, with_rules=not args.no_rules)
        except BidExtractionError as exc:
            print(f"  失败：{exc}")
            result = {
                "id": case["id"],
                "title": case["gold"].get("title") or case["id"],
                "error": str(exc),
                "requirements": {
                    "gold": len(case["gold"].get("requirements") or []),
                    "pred": 0,
                    "matched": 0,
                    "recall": 0.0,
                    "precision": 0.0,
                    "category_accuracy": 0.0,
                    "disqualification_recall": 0.0,
                    "missing": ["全部"],
                    "extras": [],
                },
                "rules": {
                    "gold": len(case["gold"].get("rules") or []),
                    "pred": 0,
                    "matched": 0,
                    "recall": 0.0,
                    "precision": 0.0,
                    "missing": [],
                },
                "compliance": None,
                "elapsed_s": 0.0,
                "pred_requirement_count": 0,
            }
        results.append(result)
        req = result["requirements"]
        rule_info = result.get("rules") or {}
        print(f"  要求 {req['matched']}/{req['gold']}，规则 {rule_info.get('matched', 0)}/{rule_info.get('gold', 0)}")

    totals = aggregate(results)
    markdown = render_markdown(settings, results, totals)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(UTC).isoformat(),
        "model": getattr(settings, "llm_model", "unknown"),
        "totals": totals,
        "results": results,
    }
    (out_dir / "latest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "latest.md").write_text(markdown, encoding="utf-8")

    print()
    print(markdown.split("## 分用例")[0])
    print(f"报告已写入 {out_dir / 'latest.md'}")
    failed = sum(1 for item in results if "error" in item)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
