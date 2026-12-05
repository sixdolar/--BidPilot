# 架构设计

## 1. 设计目标

1. **企业可用**：多租户隔离、RBAC、审计、限流、可观测性一次做齐，而不是 Demo 级接口。
2. **协议开放**：模型层只依赖 OpenAI 兼容协议（`/chat/completions`、`/embeddings`），可对接 DeepSeek、通义、vLLM、Ollama 等。
3. **零外部中间件即可跑**：默认 SQLite + 进程内限流，`uvicorn` 一条命令启动；生产再替换 PostgreSQL / Redis。
4. **离线可验证**：未配置 API Key 时降级为 Mock 模型与本地哈希向量，测试与演示不依赖外网。

## 2. 分层

```text
┌──────────────────────────────────────────────────────────┐
│ 接入层  FastAPI 中间件：请求 ID、耗时、CORS、安全响应头、错误封装 │
├──────────────────────────────────────────────────────────┤
│ 静态层  /console 单文件 Web 控制台（登录/对话/知识库/标书/资质库/管理台）  │
├──────────────────────────────────────────────────────────┤
│ API 层  auth / sessions / chat / documents / bid / qualifications / admin / health │
│         依赖注入：DB 会话、当前用户、角色校验、限流            │
├──────────────────────────────────────────────────────────┤
│ 领域层  LangGraph Agent、RAG 检索、标书抽取、资质匹配与草稿、Word 导出、审计、JWT │
├──────────────────────────────────────────────────────────┤
│ 数据层  SQLAlchemy Async ORM（SQLite / PostgreSQL）          │
└──────────────────────────────────────────────────────────┘
```

目录职责见 `README.md`，此处只记录**跨模块约定**：

- 所有业务表都带 `tenant_id`；查询必须先按 `tenant_id` 过滤，再按 `user_id` 收敛个人资源。
- 审计写入 `record_audit()` 只 `flush` 不 `commit`，与业务写操作共享同一事务，避免"操作成功但审计丢失"。
- 口令只存 `scrypt` 散列；JWT 只放 `sub / tid / role`，角色变更后旧 token 仍在有效期内（见"已知取舍"）。

## 3. 关键流程

### 3.1 登录

```text
POST /api/v1/auth/login
  → 按 email 查 User（全局唯一）
  → scrypt 校验口令（失败也写一条 denied 审计）
  → 签发 HS256 JWT（sub=user_id, tid=tenant_id, role, iss=enterprise-agent）
  → 返回 token + 用户信息
```

后续请求由 `get_current_user` 统一完成：解码 token → 联表校验用户与企业状态 → 注入 `CurrentUser`。角色判断用 `require_role("admin", "owner")`，越权修改管理员/所有者还有额外的层级校验。

### 3.2 流式对话（核心链路）

```text
POST /api/v1/chat {message, session_id?}
  → 限流（按 user_id 滑动窗口）
  → 取会话（不存在则创建）并落库用户消息（先 commit，保证可追溯）
  → 读取最近 N 条历史 → 构造 LangGraph 图（模型 + 工具 + 系统提示）
  → EventSourceResponse 持续推送：
       meta       会话/消息 ID、是否新建、模型名
       token      模型增量文本
       tool_start 工具名 + 入参预览
       tool_end   工具名 + 结果预览
       done       完整回答、token 用量、调用过的工具
       error      失败原因（同时写入助手消息 meta.failed）
  → 流结束后用**独立 DB 会话**异步落库助手消息（不阻塞响应）
```

要点：

- `graph.astream_events(version="v2")` 同时拿到模型 token 与工具生命周期事件；`on_chat_model_stream` 与 `on_chat_model_end` 用 `run_id` 去重，兼容流式/非流式模型。
- 助手消息由 `asyncio.create_task` 落库，任务引用保存在 `app.state.background_tasks`，防止被 GC；落库失败只记日志，不影响已经返回的流。
- `recursion_limit = agent_max_steps * 2 + 1`，限制"模型↔工具"往返次数，防止工具死循环。
- 系统提示与 `current_time` 工具都需要时区：统一走 `app/core/timeutil.py` 的 `resolve_timezone_or_fallback()`，缺少 IANA 时区数据时退回固定 UTC+8 并在标签里注明，Windows 上依赖 `tzdata` 包（已列入依赖）。

### 3.3 知识库

```text
上传：字节数校验 → UTF-8 解码 → 按段落聚合切分（可重叠）→ 向量化
      → documents + chunks 落库 → 原始文件存 data/uploads/<tenant_id>/
检索：query 向量化 → 取该租户全部 chunk → 余弦相似度排序 → top_k
```

未配置 `EMBEDDING_BASE_URL` 时使用**字符二元组哈希 + L2 归一化**（512 维）。它只保证"同措辞可召回"，不具备语义泛化能力，因此仅用于开发/测试；生产必须配置真实嵌入模型。

### 3.4 标书解析

```text
上传：扩展名/大小校验 → 抽文本（pypdf | python-docx | 多编码兜底）→ 存 data/bids/<tenant_id>/
      → 建 BidProject(status=extracting) 并提交 202 → 立即返回
后台：asyncio.create_task → 独立 DB 会话 → 截断到 24000 字
      → 模型输出 JSON（summary + requirements）→ 分类收敛/废标识别/指纹去重
      → 替换旧 requirements → status=ready（失败写 error 与 failed）
```

抽取结果的业务修正都在 `normalize_payload` 里做，而不是散落在路由：分类只允许五类；含"废标/否决/投标无效"字样的条目强制归为废标条款并标记必选；评分项一律不算必选；同一句话换个说法重复输出时按正文指纹（含包含关系）合并。前端轮询间隔 1.5 秒，直到 `ready` / `failed`。

### 3.5 资质自查与应答草稿

```text
POST /api/v1/bid/projects/{id}/check
  → 项目必须 ready（否则 409）；summary.check.state = checking，返回 202
  → 后台任务：读 requirements + 该租户全部 qualifications（两次独立短会话）
  → 规则打底：程序性条款直接 manual；其余按词元覆盖率/精确率打分
        score >= 0.50 → satisfied；0.28 ~ 0.50 → uncertain；否则 missing
        命中证书但已过期 → uncertain（硬降级，模型不能改回 satisfied）
  → 可选的模型复核：仅灰区/非程序性条目，一次批量返回 status/reason/matched
  → 短事务：删旧 bid_checks → 批量插入 → summary.check={state,counts,with_model} → 审计

POST /api/v1/bid/projects/{id}/drafts
  → 目标：category ∈ {scoring, qualification} 的前 10 条
  → 逐条：knowledge 检索 top3 → 模型生成 200–400 字应答（引用 [n]）
  → 证据不足写"待补充："；营业执照/财务/社保/验收等未入库材料不允许写成"已具备"
  → upsert bid_checks.draft，summary.draft={state,count,failed}
```

关键取舍：**规则先行、模型只做灰区复核**。资质是硬事实（证书号、有效期），让模型凭语义"觉得满足"会把过期证书判成合格；反过来纯规则又无法处理"ISO27001 认证范围是否覆盖系统集成"这类隐含条件，所以两者按上面的边界分工。自查与草稿都复用 202 + 轮询，理由同 3.4：单次模型调用 10–30 秒，不能占住 HTTP 连接。

### 3.6 Word 底稿导出

```text
GET /api/v1/bid/projects/{id}/export
  → 项目必须 ready 且有要求（否则 409）
  → 读 requirements + bid_checks + 租户名，在 to_thread 里用 python-docx 组装
  → Response(content=bytes, media_type=DOCX_MIME, Content-Disposition filename*=UTF-8''...)
  → 写审计 bid.project_export（GET 但会留痕，便于追踪底稿流出）
```

文档结构固定为七节：项目概览、资格自查概览（四态统计 + 缺失/待确认清单）、废标风险清单、技术应答（评分项 + 草稿）、资格条件应答（状态 + 命中资质 + 草稿）、待补充材料清单、使用说明。三个刻意的设计：

1. **生成时间是东八区**：库里统一 UTC，导出前 `_local_time` 转 `Asia/Shanghai`，避免正式文件里出现差 8 小时的"生成时间"。
2. **「待补充」按条目归组**：同一要求的多句待补充合并进一个单元格，而不是一条一行，材料清单更适合直接照着补。
3. **表格首行跨页重复**：`w:tblHeader` 让长表格翻页后仍有表头，打印出来不至于看不出来第几列。

导出的定位始终是"人工复核底稿"：封面写明 AI 辅助生成，废标条款提示不能依赖自动判定，草稿里的承诺需法务确认。不自动排版、不生成签章页。

### 3.7 合规规则引擎

```text
解析完成（bid_requirements 落库）
  → _extract_rules_for：把要求清单交给模型，只抽"数值约束"（最高限价/有效期/工期/质保/保证金）
  → normalize_rules：只留已知要求、合法类型、正数；金额口径兜底（≤1000 视为万元）；(requirement,kind) 去重
  → 落库 bid_rules，summary.rules={state:done,count}

PUT /bid/projects/{id}/facts  {price_wan, duration_days, validity_days, warranty_years, deposit_wan}
  → clean_facts 清洗 → 写 summary.facts → 审计 bid.project_facts
  → evaluate_rules：万元→元换算，按 <=/>=/== 比较（== 容差 max(0.01, 0.1%)）
  → 每条给 pass/fail/unknown + 可读结论；fail 排最前
```

分工是刻意的：**模型只负责读原文，判定交给纯函数**。报价是否超限、工期是否超期这类问题必须给出"报价 500 万元超过最高限价 486 万元，超出 14 万元"这样的可复核结论，而不能是"模型认为满足"。`rules.py` 不依赖数据库与模型，单测可以直接覆盖边界值；模型抽取失败只写 `summary.rules={state:failed}`，不影响要求清单与自查可用。

合规结果同时进入导出文档的第 3 节，未填写投标信息时导出会明确写"无法判定，请在控制台补充"。

### 3.8 离线评测

```text
eval/cases/<case>/{tender.txt|pdf|docx, gold.json}
  → scripts/eval_bid.py 逐条调用 extract_requirements / extract_rules（temperature=0）
  → 文本选择：select_relevant_text 按章节打分（真实标书 4–8 万字符，必须选章而不是截头）
  → evaluation.py：关键词全覆盖匹配 + 覆盖式精确率 + kind/数值容差规则匹配
  → 合规判定：用 gold facts 跑 evaluate_rules，与人工标注状态逐项比对
  → eval/reports/latest.{json,md}：总分、分用例、漏抽/误抽、分类偏差、判定偏差
```

指标只回答"变好还是变差"，所以匹配用确定性关键词而非 LLM 打分——否则同一份输出两次评测分数不同，改动无法归因。取舍是：同义改写会判漏、粒度合并会让"精确率"看起来偏高，这些都写在 `eval/README.md` 里，避免把评测做成自我安慰。

当前 6 个用例：3 份合成（60 条标注）+ 3 份政府采购公开招标文件（31 条关键条款标注，来自杭州/亳州/郑州，字符数 24k–52k）。真实用例只标"关键条款子集"，所以精确率只作趋势参考，主指标是废标召回与规则召回（当前均 100%）。真实数据跑出来的三个问题都改在了产品里：头部截断丢评标办法 → 章节选择；公告章节被丢导致看不到预算 → 强制保留公告/前附表/预算条款；模型对"服务期 1 年"换算不稳定 → 规则正则兜底（`infer_rules`，只补模型没给出的类型）。

### 3.9 生产化底座：PostgreSQL / Alembic / Redis / CI

```text
DATABASE_URL  ──┬─ sqlite+aiosqlite://  → 开发/单机：启动时 create_all，连接级 PRAGMA（FK/WAL/busy_timeout）
                └─ postgresql+asyncpg:// → 生产：pool_size/max_overflow/pool_recycle，启动不建表

AUTO_CREATE_TABLES=None（默认）→ dev/test 建表，prod 只校验连通性并要求 alembic upgrade head
docker-entrypoint.sh → alembic upgrade head → uvicorn（迁移失败即退出，不启动半坏服务）
```

**迁移**：`migrations/` 由 Alembic 管理，`env.py` 直接读取应用配置的 `DATABASE_URL`，SQLite 打开 `render_as_batch`（SQLite 不支持多数 `ALTER TABLE`）。初始 revision 由 `--autogenerate` 生成后人工 review；`tests/test_migrations.py` 在临时 SQLite 上跑 `upgrade → downgrade → upgrade`，并断言"迁移建出的表集合 == 模型元数据表集合"，防止模型加了表却忘了迁移、直到生产启动才炸。

**限流**：`build_rate_limiter` 按 `RATE_LIMIT_BACKEND`/`REDIS_URL` 选后端。Redis 用固定窗口（`INCR` + 首次 `EXPIRE` 的 Lua 脚本保证原子），key 里带窗口编号；Redis 超时或断连时打一条告警并降级为进程内滑动窗口——限流是保护措施，不能反过来成为对话不可用的原因。`/readyz` 会返回 `rate_limiter: redis (degraded)`，便于告警而不是摘流量。

**CI**：两个 job。`quality` 在 SQLite 上跑 lint + 全量测试；`postgres` 起 PostgreSQL 17 与 Redis 7 服务容器，先 `alembic upgrade head` 验证迁移在 PG 上可用，再用 `TEST_DATABASE_URL` 把整套接口测试跑在 PostgreSQL 上（`tests/conftest.py` 会在外部库上先 `drop_all`，保证每次从零开始）。

## 4. 数据模型

| 表 | 关键字段 | 关系 |
| --- | --- | --- |
| `tenants` | name, slug, is_active | 1:N users |
| `users` | tenant_id, email(唯一), role, is_active, last_login_at | N:1 tenant |
| `chat_sessions` | tenant_id, user_id, title, updated_at | 1:N messages |
| `messages` | session_id, role, content, meta(JSON) | N:1 session |
| `documents` | tenant_id, uploaded_by, title, chunk_count, status | 1:N chunks |
| `chunks` | document_id, tenant_id, ordinal, content, embedding(JSON) | N:1 document |
| `bid_projects` | tenant_id, user_id, name, filename, status, summary(JSON), error | 1:N bid_requirements |
| `bid_requirements` | project_id, category, title, detail, mandatory, section, page, score | N:1 project（级联删除） |
| `qualifications` | tenant_id, category, name, cert_no, level, holder, valid_until(DATE), notes | 租户级共享事实 |
| `bid_checks` | project_id, requirement_id(唯一), status, reason, matched_name, confidence, draft | N:1 project；1:1 requirement |
| `bid_rules` | project_id, requirement_id, kind, operator, value(Float), unit, quote | N:1 project；N:1 requirement |
| `audit_logs` | tenant_id, user_id, action, resource_*, status, ip, detail | 无外键（保留历史） |

主键统一为 32 位 hex UUID 字符串，避免自增 ID 泄露规模。时间统一 UTC 存储，出参序列化为 `...Z`。

SQLite 连接建立时执行 `PRAGMA foreign_keys=ON / journal_mode=WAL / busy_timeout=5000`，兼顾参照完整性与并发读。

## 5. 安全控制

| 风险 | 措施 |
| --- | --- |
| 口令泄露 | scrypt(N=16384, r=8, p=1) + 随机盐，常数时间比较 |
| 越权访问 | 所有查询强制 `tenant_id`；个人资源再校验 `user_id`；不一致统一返回 404 |
| 角色提升 | `member < admin < owner`；只有 owner 能创建/修改 admin；owner 不可被他人停用或改密 |
| 暴力登录 | 失败登录写审计；生产建议在网关再加 IP 维度限流 |
| 刷接口 | 进程内滑动窗口限流（默认 60 次/分钟/用户），返回 429 + `Retry-After` |
| SSRF | `http_get` 仅允许 HTTPS、域名白名单，解析后拦截私网/环回地址，限制响应大小 |
| XSS / 点击劫持 | `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy` |
| 信息泄露 | 统一错误响应只返回 code/message/request_id，堆栈仅进日志 |
| 配置错误 | `ENVIRONMENT=prod` 时拒绝默认 `SECRET_KEY` 与 `CORS_ORIGINS=*` |

## 6. 可观测性

- 日志：单行 JSON，含 `timestamp / level / logger / message / request_id / user_id / extra_fields`，可直接采集到 Loki/ELK。
- 请求：响应头返回 `X-Request-ID`、`X-Process-Time-Ms`；同一请求内日志共享 `request_id`。
- 指标：`/metrics` 暴露 Prometheus 文本格式（请求数、5xx 数、对话数、token 总量、运行时长）。
- 探针：`/healthz` 存活、`/readyz` 探测数据库连通性。

## 7. 扩展点

| 需求 | 做法 |
| --- | --- |
| 新增工具 | 在 `app/core/agent/tools.py` 用 `@tool` 定义并入 `build_tools()`，系统提示会自动带上工具名 |
| 换模型供应商 | 改 `LLM_BASE_URL / LLM_MODEL`；任何 OpenAI 兼容网关均可 |
| 换向量模型 | 配置 `EMBEDDING_BASE_URL / EMBEDDING_MODEL`；接口需兼容 `POST /embeddings` |
| 换数据库 | 安装 `asyncpg` 并设置 `DATABASE_URL=postgresql+asyncpg://...`，ORM 无需改动 |
| 多副本限流 | 用 Redis 实现 `RateLimiter.hit()` 的同一接口，替换 `app.state.rate_limiter` |
| 接入企业 SSO | 在 `auth` 路由增加 OIDC 回调，签发本系统 JWT；`get_current_user` 不变 |
| 前端扩展 | 已内置 `app/static/index.html` 并挂载到 `/console`（纯静态、零构建、无 CDN）；需要 Vue/React 时替换该目录即可，后端只依赖 `/api/v1` 与 SSE |
| 文档格式扩展 | PDF/DOCX 在 `app/core/rag/ingest.py` 前增加解析步骤，并把上传路由改为后台任务 |

## 8. 已知取舍与路线图

- **JWT 无状态**：停用用户后，已签发 token 在过期前仍可用；`get_current_user` 每次查库可缓解（已实现），但角色变更同样实时生效——这是有意的"每次请求校验"设计，代价是一次额外查询。
- **限流双后端**：默认进程内滑动窗口；配置 `REDIS_URL` 后切到 Redis 固定窗口（多副本共享）。Redis 故障自动降级为进程内，`/readyz` 标记 degraded；固定窗口在交界处最多 2 倍放行，需要更平滑时可换令牌桶。
- **向量检索为内存暴力扫描**：租户内 chunk 全量载入计算余弦，万级以内可接受；更大规模应接 pgvector / Milvus，并改为 ANN 索引。
- **两类文件的解析策略不同**：知识库 RAG 只接受文本类文件（PDF/DOCX 需先转文本，保证切分与引用可追溯）；标书模块直接解析 PDF/DOCX 并在后台任务里抽取要求，失败会落 `error` 而不是静默空结果。
- **标书模块目前是 P5**：抽取 + 清单 + 资质库 + 资格自查 + 应答草稿 + 合规规则 + Word 底稿导出 + 离线评测（3 份合成标书）。真实标书标注、评分办法的隐含规则仍是下一步；扫描件 PDF 无 OCR，首版只解析前 24000 字。
- **合规判定用代码而不是模型**：模型只抽数值约束，比较与文案由 `rules.py` 的纯函数完成，结论可复核、可单测；代价是只能覆盖五类显式数值条款，复杂计价公式（阶梯报价、评分加权）仍需人工，金额口径依赖"≤1000 视为万元"的兜底换算。
- **导出的 Word 是底稿而不是成品**：不做自动排版、签章页与目录；生成时间转东八区、表格跨页重复表头、待补充按条目归组，都是为了让投标负责人能直接在上面改。
- **资质匹配用启发式而非向量**：按词元覆盖率/精确率打分，优点是结果可解释、能硬编码"过期不算满足"；代价是同义表述（"信息安全认证" vs "ISO27001"）召回不足，跨行业别名需要维护词表，灰区依赖模型复核。
- **迁移只有一条初始 revision**：后续模型变更要 `alembic revision --autogenerate` 后人工 review；SQLite 下 ALTER 走 batch 模式，复杂变更仍建议在 PostgreSQL 上验证。
- **SSE 断线重连**：未实现 `Last-Event-ID` 续传，刷新后从消息表恢复历史。
- **控制台为单文件纯文本渲染**：回答按纯文本展示（未接 Markdown），会话列表分页/搜索、刷新令牌与 SSO 尚未实现；作为"开箱即用"的运维与联调界面，生产可替换为独立前端。


