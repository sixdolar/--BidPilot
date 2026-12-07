# 标书抽取评测集

这里的评测回答一个问题：**换一个模型、改一版提示词、动一次 `normalize_payload`，效果到底变好还是变差了？**

没有评测时，判断依据只能是"拿样例文件看一眼，感觉还行"；有了评测，至少能看到召回、精确、废标召回、规则召回与合规判定准确率的变化方向。

## 目录约定

```text
eval/
  cases/
    seed-001/            # 一个用例一个目录
      tender.txt         # 招标文件：.txt / .md / .pdf / .docx 任一
      gold.json          # 人工标注的标准答案
  reports/
    latest.json          # 最近一次运行的原始指标（脚本生成）
    latest.md            # 最近一次运行的报告（脚本生成）
```

### gold.json 格式

```json
{
  "title": "用例名称",
  "source": "synthetic-seed-v1 或 公开招标文件 URL",
  "requirements": [
    {"label": "营业执照", "category": "qualification", "must_contain": ["营业执照"]},
    {"label": "保证金", "category": "disqualification", "must_contain": ["保证金", "5 万元"]}
  ],
  "rules": [
    {"kind": "price_limit", "value": 4860000},
    {"kind": "duration_days", "value": 120}
  ],
  "facts": {"price_wan": 500, "duration_days": 110},
  "compliance": {"price_limit": "fail", "duration_days": "pass"}
}
```

- `requirements[].must_contain`：预测条目的**标题 + 正文**里必须全部出现这些关键词，才算命中。
  关键词要选"这句话独有、又不容易被改写的词"，例如 `保证金` + `5 万元`，不要用"投标人应"这种到处都有的词。
- `category` 取 `qualification / scoring / disqualification / format / other`。
- `rules` 只标 `kind` 与 `value`（金额单位是元，由 `normalize_rules` 统一）；`operator` 可省略。
- `facts` 与 `compliance` 可选：填了才会评"合规判定准确率"。

## 运行

```bash
.venv\Scripts\python.exe scripts\eval_bid.py          # 全部用例
.venv\Scripts\python.exe scripts\eval_bid.py --limit 1
.venv\Scripts\python.exe scripts\eval_bid.py --cases eval\cases\real-002   # 只跑一个用例
.venv\Scripts\python.exe scripts\eval_bid.py --no-rules
```

脚本会调用真实模型（每个用例两次：抽要求 + 抽规则），注意费用与耗时；报告写入 `eval/reports/`。

## 指标口径

| 指标 | 含义 | 为什么重要 |
| --- | --- | --- |
| 要求召回 | 标注条目被抽到的比例 | 漏一条资格条件就可能废标 |
| 要求精确 | 抽到的条目里命中的比例 | 误抽多了，业务人员要在噪音里找重点 |
| 分类准确 | 命中条目里分类正确的比例 | 分错类比漏抽更难发现 |
| 废标召回 | 废标类标注被抽到的比例 | **最优先看这个指标**，宁多勿漏 |
| 规则召回/精确 | kind + 数值（±0.5%）匹配 | 数值抽错，合规判定必然错 |
| 合规判定准确 | 用 gold facts 跑出的状态与人工标注一致的比例 | 这是最终交付结论，错一条就是误导 |

## 已知局限

- **真实用例只标关键条款**：`real-00x` 每份只有 8–13 条标注（资格/评分/废标/格式为主），模型实际会抽 40–60 条——真实标书的要求总数远超人工标注量。所以真实用例的**精确率只反映"抽出的关键条款比例"，不能当误报率读**；精确率请以合成用例为基准。
- **seed 用例是合成的**：来自本项目样例招标文件，覆盖面窄、措辞干净，分数会偏乐观。
- **关键词匹配不是语义匹配**：同义改写（"信息安全认证" vs "ISO27001"）会判漏；这是刻意取舍，为了可复现，不引入 LLM 打分。
- **超长文件不再按头部硬截断**：`select_relevant_text` 先按章节打分，再用"标题 + 关键词窗口"压缩超长章节，并给评分、截止、资格、技术参数各留固定名额（`_RESERVE_GROUPS`），保证公告/前附表/预算条款不被预算挤掉；但扫描件、跨页表格仍可能丢字，看 `summary.truncated` 判断是否被截断。
- **规则指标只看 kind + 数值，不看 operator**：同一条"服务期 1 年"可以读成上限也可以读成下限，方向错会直接体现在合规判定准确率上；规则召回回答的是"这个数有没有读到"。
- **失败用例按 0 分计入**：早期版本会把调用失败的用例排除在宏平均外（曾出现 4 个成功用例报出 97.5% 的虚高召回）；现在报告头写"成功 X / 失败 Y"，失败用例进入总分，报告另有"失败用例"段。
- 用例少时宏平均波动大，加真实标书比反复调提示词更有意义。

## 已纳入的真实用例

| 用例 | 项目 | 页数 | 字符数 | 标注 |
| --- | --- | --- | --- | --- |
| real-001 | 杭州国际旅行卫生保健中心试剂耗材供货 | 80 | 51,633 | 13 条要求 + 3 条规则 |
| real-002 | 亳州市人民医院艾滋病防治（货物类示范文本） | 75 | 43,634 | 10 条要求 + 3 条规则 |
| real-003 | 郑州市公安局中原分局物业服务 | 50 | 24,250 | 8 条要求 + 3 条规则 |

取材脚本：`scripts/fetch_tenders.py`（下载 PDF 并抽文本到 `data/real_tenders/`）、`scripts/build_gold.py`（按人工规格生成 gold 并校验关键词真的在正文里）。

## 加真实标书的建议流程

1. 从政府采购网/公共资源交易中心下载**公开**招标文件（PDF/Word），放到新目录 `eval/cases/real-00x/`；
2. 人工通读，按"资格条件 / 评分办法 / 废标条款 / 格式与递交"四类标 15–30 条，写进 `gold.json`；
3. 数值约束单独标 `rules`，并给一组自己设定的投标数据 `facts` 与期望结论；
4. 跑 `eval_bid.py`，把 `ambiguous`（可标可不标）的条目先记下来，不要为了分数删掉它们——那会把评测变成自我安慰。
