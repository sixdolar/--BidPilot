---
name: tender-extraction-triage
description: 当标书评测出现"某条要求/某条数值规则没被抽到"、需要判断问题出在上下文选择、提示词、分类口径还是模型随机性时使用；给出可复现的排查顺序与判定标准，避免靠改 gold 或反复换提示词碰运气。
---

# 标书抽取漏抽排查

目标：在一次评测之后，用 3 分钟回答一个问题——**这条为什么没抽到，应该改哪一层？**

## 先决条件

- 已有一份漏抽清单：`eval/reports/latest.md` 的"漏抽与误抽"段，或本次评测打印的逐条差异。
- 用例目录 `eval/cases/<case>/` 下同时有 `tender.txt` 与 `gold.json`。
- 在仓库根目录、用项目 `.venv` 执行命令。

## 排查顺序（不要跳步）

1. **确认关键词在原文里**
   ```powershell
   .venv\Scripts\python.exe skills\tender-extraction-triage\scripts\check_coverage.py real-002
   ```
   - 输出"全文也没有（gold 关键词写错）"：先修 `gold.json`。关键词要选原文独有、不会被同义改写的短语。
   - 输出"全文有、选中文本没有"：问题在 `app/core/bid/extract.py` 的 `select_relevant_text`，不是模型。

2. **只看一个用例，缩短反馈环**
   ```powershell
   .venv\Scripts\python.exe scripts\eval_bid.py --cases eval\cases\real-002
   ```
   单用例能排除"别的用例挤占注意力"的干扰，也能把一次全量评测从几分钟压到几十秒（仍会调两次模型）。

3. **区分三种失败**
   | 现象 | 判定 | 改哪里 |
   | --- | --- | --- |
   | 关键词没进上下文 | 上下文选择 | `_CRITICAL_RE` / `_RESERVE_GROUPS` / 章节权重，补测试 |
   | 在上下文里但完全没抽 | 提示词或抽取粒度 | `SYSTEM_PROMPT` 增加一条可检验的规则，并写一条断言它的用例 |
   | 抽到了但分类错 | 分类口径 | 分类说明里写清边界（如"资格条款带'不满足即无效'仍归 qualification"） |
   | 数值规则缺失 | 规则层 | 先看 `infer_rules` 正则是否覆盖；再确认候选条目里有没有这条要求 |

4. **改动前后各跑 3 次**
   单次评测有 1–2 条抖动。要看的是三次的**宏平均**方向，而不是某一次的高点：
   ```powershell
   .venv\Scripts\python.exe scripts\eval_bid.py
   .venv\Scripts\python.exe scripts\eval_bid.py
   .venv\Scripts\python.exe scripts\eval_bid.py
   ```
   把三次 `eval/reports/latest.md` 的汇总表抄到一张纸上对比；只有三次都变好，才算真的修好了。

## 修复原则

- **一次只动一层**：上下文问题不要顺手改提示词，否则分数变化无法归因。
- **改通用规则，不为单条打补丁**：例如"投标截止时间"漏了，应该补"截止类关键词 + 保留名额"，而不是在 gold 里删掉它。
- **每处修复都补一条单测**：`tests/test_bid_text.py`（章节选择）、`tests/test_bid_rules.py`（数值兜底）、`tests/test_bid_eval.py`（指标口径）。
- **不要动评分标准**：`score_requirements` 的覆盖式匹配、`score_rules` 忽略 operator，都是刻意的口径；觉得不对先看 `eval/README.md` 的理由。

## 常见误判

- **模型输出被截断**（`max_tokens`）会被报成"JSON 解析失败"，不是"模型不会抽"。先看报错字符位置，再查 `LLM_MAX_TOKENS`。
- **评测失败用例被排除**会让召回虚高；报告头应显示"成功 X / 失败 Y"，失败按 0 分计。
- **把 gold 当唯一真理**：真实标书只标关键条款子集，模型多抽不等于错。精确率低先看是不是标注口径问题。

## 输出格式

排查完只回三样东西：
1. 结论：哪一层出问题（上下文 / 提示词 / 分类 / 规则 / 标注）；
2. 证据：关键词在选中文本中的存在性、单用例指标、三次跑分；
3. 改动与验证：改了哪个文件、补了哪条测试、三次评测的宏平均。

## 附：本 skill 的文件

- `scripts/check_coverage.py`：打印标注关键词在全文与选中文本中的覆盖情况。
- 本目录只作学习样例，**未接入 DSH**；接入方式见 `skills/README.md`。
