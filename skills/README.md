# 项目里的 skills（学习样例，未接入 DSH）

这个目录放的是 Agent Skill 的样例，**不会**被 DSH 自动加载——把它当成一份可以参考、可以复制走的说明书，而不是运行时配置。

## 一个 skill 长什么样

```text
skills/
  tender-extraction-triage/     # 一个目录就是一个 skill，目录名建议与 name 一致
    SKILL.md                    # 必需：YAML frontmatter + 正文
    scripts/
      check_coverage.py         # 可选：脚本、模板、参考资料
```

`SKILL.md` 的 frontmatter 只有两个必填字段：

```yaml
---
name: tender-extraction-triage
description: 当……时使用；它解决什么问题、什么时候该加载。
---
```

- `name`：小写、短横线分隔，运行时用它来调用。
- `description`：**写给"要不要加载它"这个决策看的**。写清触发条件（"当评测出现漏抽时"），不要写成功能简介（"一个排查工具"）。

正文则是"加载之后怎么干"的操作手册：先决条件、步骤、命令、判定标准、常见坑。DSH 的约定是**渐进披露**——正文只放每次都要用的内容，长篇资料放 `references/`，需要时再读。

## 为什么现在不接入

DSH 的技能来自已安装的技能包/预设，项目里的 `skills/` 不在它的扫描路径里，所以：

- 改这个目录不会影响任何 Agent 行为；
- 也不会出现在会话的可用技能列表里。

要真正接入，需要把 skill 打包成 bundle/插件再安装，或放进 profile 里已安装的技能包——那是下一步的事。现在的目标是先看懂"一个 skill 由什么组成、怎么写出可执行的步骤"。

## 这个样例在教什么

`tender-extraction-triage` 是"标书抽取漏抽排查"的操作手册，它示范了四件事：

1. **描述触发条件**，而不是罗列功能；
2. **把命令写死**（含虚拟环境路径与参数），让执行者不用猜；
3. **给出判定表**，把"现象 → 原因 → 改哪一层"固定下来，避免凭感觉改提示词；
4. **自带一个可运行的小脚本**，让"检查关键词是否进了上下文"这件事从手工变成一条命令。

## 怎么验证它有效

```powershell
# 1) 脚本能跑，且对已知用例给出结论
.venv\Scripts\python.exe skills\tender-extraction-triage\scripts\check_coverage.py real-002

# 2) 单用例评测能跑（会调两次模型）
.venv\Scripts\python.exe scripts\eval_bid.py --cases eval\cases\real-002
```

如果第 1 步报"上下文缺失"，说明 skill 里描述的第一层排查确实能抓到问题；如果输出 0 条缺失，就继续按 SKILL.md 的第 3 步判断是提示词还是模型抖动。
