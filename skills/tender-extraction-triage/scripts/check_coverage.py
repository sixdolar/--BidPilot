"""检查一份评测用例的标注关键词是否真的进了模型上下文。

用法（仓库根目录）：
    .venv\\Scripts\\python.exe skills\\tender-extraction-triage\\scripts\\check_coverage.py real-002

输出两类问题：
- 全文有、选中文本没有：select_relevant_text 没把这一节选进来，属于上下文缺失；
- 全文也没有：gold.json 的关键词写错了，先修标注再谈效果。

退出码：有任何上下文缺失返回 1，否则 0。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.bid.evaluation import normalize_text  # noqa: E402
from app.core.bid.extract import select_relevant_text  # noqa: E402


def main(case: str) -> int:
    base = ROOT / "eval" / "cases" / case
    if not (base / "gold.json").exists():
        print(f"找不到用例：{base}")
        return 2

    gold = json.loads((base / "gold.json").read_text(encoding="utf-8"))
    text = (base / "tender.txt").read_text(encoding="utf-8")
    selected, truncated = select_relevant_text(text)
    full, window = normalize_text(text), normalize_text(selected)

    missing_context = 0
    for item in gold.get("requirements", []):
        absent = [word for word in item.get("must_contain", []) if normalize_text(word) not in window]
        if not absent:
            continue
        missing_context += 1
        in_full = all(normalize_text(word) in full for word in absent)
        where = "全文有、选中文本没有" if in_full else "全文也没有（gold 关键词写错）"
        print(f"[上下文缺失] {item['label']}: {absent}（{where}）")

    print(
        f"选中 {len(selected)} 字符（truncated={truncated}），"
        f"标注 {len(gold.get('requirements', []))} 条，上下文缺失 {missing_context} 条"
    )
    return 1 if missing_context else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("用法: check_coverage.py <case-name，例如 real-002>")
        raise SystemExit(2)
    raise SystemExit(main(sys.argv[1]))
