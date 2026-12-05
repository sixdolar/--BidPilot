# 标航 BidPilot · 投标应答助手

[![CI](https://github.com/sixdolar/--BidPilot/actions/workflows/ci.yml/badge.svg)](https://github.com/sixdolar/--BidPilot/actions/workflows/ci.yml)

标航（BidPilot）是给投标团队用的 AI 应答助手：上传招标文件，自动抽取资格条件、评分办法与废标条款，逐条生成带引用的应答草稿，并检查漏项与风险——目标是**少废标、省时间、把老投标人的经验沉淀下来**。

底座是一个 **FastAPI + LangGraph + OpenAI 兼容模型** 的企业级 Agent 平台：多租户隔离、RBAC 权限、工具调用、知识库 RAG、审计日志、可观测指标，外加一个开箱即用的 Web 控制台。

后端不绑定任何模型厂商——任何兼容 `/chat/completions` 的网关（DeepSeek、通义、vLLM、One-API、OpenAI）都能直接接入；未配置 Key 时自动降级为离线 Mock 模型，整条链路仍可联调。

![对话界面](docs/screenshots/ui-chat.png)

## 功能特性

| 能力 | 说明 |
| --- | --- |
| 多租户 | 注册即创建独立企业空间，会话、文档、成员、审计全部按 `tenant_id` 隔离 |
| 认证与权限 | JWT（HS256）+ scrypt 口令散列；角色 `owner > admin > member`，管理接口做越权校验 |
| 智能对话 | LangGraph `agent ↔ tools` 循环，SSE 流式输出，多轮上下文，前端实时展示工具调用过程 |
| 工具调用 | 知识库检索、计算器、当前时间、受限 HTTP 请求（仅 HTTPS + 域名白名单 + 私网地址拦截） |
| 知识库 RAG | 上传 txt/md/csv/json/html，自动切分、向量化、余弦检索；未配置嵌入服务时用本地哈希向量兜底 |
| 标书解析 | 上传 PDF / Word / txt 招标文件，真实模型抽取资格条件、评分办法、废标条款与格式要求，自动去重、按分类归档 |
| 应答清单 | 按「废标条款 / 资格条件 / 评分办法 / 格式与递交」分组，废标条款强制标记「必须响应」，顶部汇总买方、预算、截止时间 |
| 资质库 | 维护公司证书、业绩案例、人员证书与财务信息，记录有效期；过期资质自动标记，作为资格自查的唯一事实来源 |
| 资格自查 | 规则匹配打底、模型复核灰区，逐条给出「已满足 / 缺失 / 待确认 / 人工核对」与依据；过期证书不会被判成满足 |
| 应答草稿 | 针对评分项与资格条件逐条生成应答段落，引用知识库编号，证据不足时明确写「待补充」而不是编造 |
| 合规自检 | 把报价/工期/有效期/质保/保证金抽成数值规则，填写投标信息后由代码确定性判定，输出「超过最高限价 486 万元，超出 14 万元」这类可复核结论 |
| Word 导出 | 一键导出应答底稿：封面与 AI 声明、项目概览、四态自查统计、合规自检结论、废标风险清单、逐条应答、待补充材料清单 |
| 审计日志 | 登录、注册、成员变更、文档上传/删除、密码重置等关键操作留痕（含 IP 与操作人） |
| 可观测性 | 单行 JSON 日志、请求 ID 贯穿全链路、`/healthz` `/readyz` `/metrics` 探针与指标 |
| 安全基线 | 用户级限流、CORS 白名单、安全响应头、统一错误响应（不泄露堆栈）、生产配置强校验 |
| Web 控制台 | 登录、会话、流式对话、知识库上传/检索、标书解析与自查、资质库、成员管理、审计查看，纯静态零构建 |
| 离线评测 | 3 份标注招标文件、按召回/精确/废标召回/规则召回/合规准确率打分，改动提示词或模型后能立刻比较效果 |
| 离线可用 | 未配置 `LLM_API_KEY` 时使用 Mock 模型，接口与前端体验均可完整跑通 |

## 快速开始

```bash
cd D:\标航BidPilot
python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux / macOS
# source .venv/bin/activate

pip install -e ".[dev]"          # 国内网络可加 -i https://pypi.tuna.tsinghua.edu.cn/simple
cp .env.example .env             # Windows: copy .env.example .env
# 按需填入 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
uvicorn app.main:app --reload --port 8088
```

启动后：

- 控制台：<http://127.0.0.1:8088/console/>
- 交互式 API 文档：<http://127.0.0.1:8088/docs>
- 健康检查：<http://127.0.0.1:8088/healthz>

首次启动自动建表，并按 `.env` 创建默认企业空间与管理员：`admin@example.com / Admin@123456`（对应 `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD`，**上线前务必修改**）。

> Windows 提示：中文日志在旧版控制台可能显示为乱码，启动前设置 `set PYTHONUTF8=1`（或 `$env:PYTHONUTF8='1'`）即可。时区数据已通过 `tzdata` 依赖内置，无需额外配置。

### 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_NAME` | `标航 BidPilot` | 服务名 |
| `ENVIRONMENT` | `dev` | `dev` / `test` / `prod`；`prod` 会强制校验密钥与 CORS |
| `SECRET_KEY` | 开发占位值 | JWT 签名密钥，生产必须换成随机值 |
| `DATABASE_URL` | `sqlite+aiosqlite:///./data/agent.db` | 异步连接串，可换 `postgresql+asyncpg://…` |
| `AUTO_CREATE_TABLES` | 空（dev/test 建、prod 不建） | 生产必须为 `false`，schema 交给 Alembic |
| `DB_POOL_SIZE` / `DB_MAX_OVERFLOW` | `5` / `10` | PostgreSQL 连接池（SQLite 忽略） |
| `LLM_BASE_URL` | `https://api.deepseek.com/v1` | OpenAI 兼容网关地址 |
| `LLM_API_KEY` | 空 | 为空时使用 Mock 模型 |
| `LLM_MODEL` | `deepseek-chat` | 模型名 |
| `LLM_TEMPERATURE` / `LLM_TIMEOUT_SECONDS` | `0.2` / `120` | 采样温度与超时 |
| `EMBEDDING_BASE_URL` | 空 | 为空时使用本地哈希向量（非语义检索，生产建议配置） |
| `EMBEDDING_MODEL` | `text-embedding-3-small` | 嵌入模型名 |
| `ALLOW_REGISTRATION` | `true` | 是否允许自助注册新企业 |
| `MAX_HISTORY_MESSAGES` | `30` | 带回模型的历史消息条数 |
| `AGENT_MAX_STEPS` | `8` | 工具循环最大步数 |
| `HTTP_TOOL_ALLOWED_HOSTS` | `[]` | `http_get` 允许的域名，JSON 数组；留空即禁用该工具 |
| `RAG_CHUNK_SIZE` / `RAG_CHUNK_OVERLAP` | `800` / `120` | 切分粒度 |
| `RAG_TOP_K` / `RAG_MAX_UPLOAD_MB` | `4` / `5` | 检索条数与上传大小上限 |
| `RATE_LIMIT_PER_MINUTE` | `60` | 单用户每分钟对话次数 |
| `RATE_LIMIT_BACKEND` | `auto` | `auto`/`memory`/`redis`；有 `REDIS_URL` 时优先 Redis |
| `REDIS_URL` | 空 | 多副本限流共享计数；留空退化为进程内 |
| `REDIS_TIMEOUT_SECONDS` | `1.5` | Redis 连接/命令超时，超时即降级 |
| `BID_MAX_UPLOAD_MB` | `20` | 招标文件上传大小上限 |

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/auth/register` | 注册企业 + 所有者账号 |
| POST | `/api/v1/auth/login` | 登录获取 JWT |
| GET | `/api/v1/auth/me` | 当前用户信息 |
| POST | `/api/v1/auth/password` | 修改密码 |
| GET/POST | `/api/v1/sessions` | 会话列表 / 新建会话 |
| GET | `/api/v1/sessions/{id}/messages` | 会话消息列表 |
| PATCH/DELETE | `/api/v1/sessions/{id}` | 重命名 / 删除会话 |
| POST | `/api/v1/chat` | 流式对话（SSE：`meta` `token` `tool_start` `tool_end` `done` `error`） |
| POST/GET | `/api/v1/documents` | 上传入库 / 文档列表 |
| DELETE | `/api/v1/documents/{id}` | 删除文档及其切片 |
| POST | `/api/v1/documents/search` | 知识库检索 |
| POST/GET | `/api/v1/bid/projects` | 上传招标文件（202，后台解析）/ 标书项目列表 |
| GET/DELETE | `/api/v1/bid/projects/{id}` | 项目详情（要求清单、自查状态与草稿）/ 删除项目及条目 |
| POST | `/api/v1/bid/projects/{id}/check` | 触发资质自查（202，后台任务） |
| POST | `/api/v1/bid/projects/{id}/drafts` | 触发应答草稿生成（202，后台任务） |
| GET | `/api/v1/bid/projects/{id}/rules` | 合规规则清单（模型抽取的数值约束） |
| GET | `/api/v1/bid/projects/{id}/compliance` | 合规判定结果（按已保存的投标信息） |
| PUT | `/api/v1/bid/projects/{id}/facts` | 保存投标信息并重新判定 |
| GET | `/api/v1/bid/projects/{id}/export` | 导出 Word 应答底稿（docx 附件） |
| GET/POST | `/api/v1/qualifications` | 资质库列表 / 新增资质 |
| PATCH/DELETE | `/api/v1/qualifications/{id}` | 修改 / 删除资质 |
| GET/POST | `/api/v1/admin/users` | 成员列表 / 创建成员 |
| PATCH | `/api/v1/admin/users/{id}` | 修改角色、姓名、启停 |
| POST | `/api/v1/admin/users/{id}/password` | 重置成员密码 |
| GET | `/api/v1/admin/audit` | 审计日志（分页） |
| GET | `/api/v1/admin/stats` | 用量概览 |
| GET | `/healthz` `/readyz` `/metrics` | 探针与 Prometheus 指标 |

### 对话调用示例

```bash
TOKEN=$(curl -s http://127.0.0.1:8088/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@example.com","password":"Admin@123456"}' | jq -r .access_token)

curl -N http://127.0.0.1:8088/api/v1/chat \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"message":"帮我查一下知识库里关于差旅报销的规定"}'
```

SSE 事件顺序：`meta`（会话/消息 ID、模型名）→ 若干 `token`（增量文本）→ 可选 `tool_start` / `tool_end` → `done`（完整内容、用量、调用过的工具）；异常时返回 `error` 并保留已生成内容。

## 验证

```bash
pytest                                    # 79 项测试（接口 + 标书规则 + 评测指标 + 限流/迁移，SQLite 与 PostgreSQL 双跑）
ruff check app tests scripts              # 静态检查
python scripts/smoke_test.py --base-url http://127.0.0.1:8088   # 对运行中的服务跑真实链路
python scripts/load_test.py --total 200 --concurrency 20        # 并发压测（输出 p50/p95/p99）
```

`scripts/ui_check.py` 用 Playwright（本机 Edge，无需下载浏览器）走一遍「登录 → 对话 → 上传 → 检索 → 标书解析 → 资质自查 → 应答草稿 → 导出 Word → 资质库 → 管理台」，并输出截图，适合发版前自检；`scripts/chat_probe.py` 用来单独观察一次真实模型调用的首 token 延迟、工具调用与用量；`scripts/export_e2e.py` 单独验证导出接口并打印文档结构。

### 试一下标书解析

```bash
python scripts/make_tender_sample.py     # 生成 data/tender_sample.docx（虚构招标文件）
```

启动服务后打开控制台 →「标书」→ 选择该文件 →「上传并解析」，10–40 秒后可看到按分类汇总的要求清单。解析依赖真实的 `LLM_API_KEY`；未配置时会明确提示而不是返回空结果。

![标书解析界面](docs/screenshots/ui-bid.png)

解析完成后点「资质自查」：先用规则把要求与「资质库」里的证书、业绩、人员逐条对比，灰区再交给模型复核，结果分「已满足 / 缺失 / 待确认 / 人工核对」四态，并给出判断依据。过期证书不会被判成满足，程序性条款（密封、签章、保证金）统一转人工。

![资质自查界面](docs/screenshots/ui-bid-check.png)

再点「生成应答草稿」，会为评分项与资格条件逐条生成 200–400 字的应答段落，引用知识库编号；证据不足时明确写「待补充：」，不会编造业绩或资质。

![应答草稿界面](docs/screenshots/ui-bid-draft.png)

「合规自检」把报价、工期、有效期、质保、保证金这类能数值比较的约束抽成规则，填写投标信息后由代码判定通过/不通过，并给出「超过最高限价 486 万元，超出 14 万元」这样的可复核结论；判定结果同样写进导出的 Word。

![合规自检界面](docs/screenshots/ui-bid-compliance.png)

![资质库界面](docs/screenshots/ui-quals.png)

最后点「导出 Word」，下载的 docx 可以直接交给投标负责人改：封面带 AI 声明与东八区生成时间，正文含项目概览、四态自查统计、合规自检结论、「废标风险清单」、逐条应答草稿，以及把草稿里所有「待补充」汇总成的材料清单。

![导出 Word 底稿](docs/screenshots/ui-export.png)

## 评测

"能跑通"与"效果好"是两件事。标书模块配了一套离线评测，用来回答**换模型、改提示词、动规范化逻辑之后，效果到底变好还是变差**：

```bash
python scripts/eval_bid.py          # 跑 eval/cases 下全部用例，报告写入 eval/reports/
```

当前 6 份招标文件（3 份合成 + 3 份政府采购公开招标文件，共 91 条标注要求、22 条数值规则）在 `deepseek-chat` 上的结果：

| 指标 | 合成用例 | 全部 6 例 | 说明 |
| --- | --- | --- | --- |
| 要求召回 | 100% | 96.2% | 真实标书里评分细则常被合并抽取，会漏 1–2 条 |
| 分类准确 | 95.2% | 89.7% | 边界：资格条款带"不满足即无效"、投标截止时间归哪类 |
| 废标条款召回 | 100% | 100% | 最优先指标：漏一条就可能废标 |
| 数值规则召回 | 100% | 100% | 报价/有效期/工期/质保/保证金 |
| 合规判定准确 | 100% | 100% | 用标注投标数据跑出的通过/不通过全部正确 |
| 要求精确 | 100% | 58.3% | 真实用例只标注"关键条款子集"，不是全文逐条标注，精确率天然偏低 |

真实标书暴露了四类只有跑数据才会发现的问题，都已修掉：① 24k 字符截断会丢掉 2 万字之后的评标办法 → 改成按章节打分选择，并用"标题 + 关键词窗口"压缩超长章节；② 模型看不到预算金额与截止时间 → 强制保留公告、须知前附表与预算条款；③ 评分构成、递交截止、资格通用条款漏抽 → 提示词补第 9–11 条，并给评分/截止/资格/技术参数各留固定名额；④ 数值规则随模型抖动 → 正则兜底（含中文数字与"年月天"换算）、工期冲突取基础期限、`operator` 不参与规则指标（方向错误交给合规准确率暴露）。

评测本身也修过一次"虚高"：早期 `aggregate()` 把调用失败的用例排除在总分外，报告曾显示 97.5% 召回（实际只有 4 个用例成功）。现在失败用例按 0 分计入，报告头明确写"成功 X / 失败 Y"。另外把 `LLM_MAX_TOKENS` 提到 8192，并在 JSON 解析失败时追加提示重试一次，避免长标书输出被截断。

评测口径刻意用**确定性关键词匹配**而不是让 LLM 打分：同一份输出重复评测必须得到同一个分数，否则无法判断改动是否有效。代价是同义改写会判漏，取舍写在 [`eval/README.md`](eval/README.md)。

已知局限：真实用例只标注了每份 8–13 条关键条款，因此精确率只能看趋势不能当绝对值；3 份真实文件都是电子版 PDF，扫描件、复杂表格没有覆盖。单次运行也有波动（同一用例换一次会差 1–2 条），重要改动建议连跑 3 次看趋势。

## 架构

```text
浏览器 / 客户端 ──HTTP/SSE──▶ FastAPI（请求 ID · 限流 · CORS · 安全头 · 统一错误）
                                 │
                                 ├─ API 层   auth / sessions / chat / documents / bid / qualifications / admin / health
                                 ├─ 服务层   LangGraph Agent（工具循环）、RAG 入库与检索、标书解析、资质自查、草稿生成、合规规则判定、审计
                                 ├─ 核心层   security、timeutil、embeddings、chunking、tools、bid 抽取与规则匹配
                                 └─ 数据层   SQLAlchemy Async + SQLite / PostgreSQL（Alembic 迁移）
```

目录结构：

```text
标航BidPilot/
├── app/
│   ├── api/              # 路由与依赖（认证、会话、对话、知识库、标书、资质、管理、健康）
│   ├── core/
│   │   ├── agent/        # LangGraph 图、模型工厂、工具、提示词
│   │   ├── bid/          # 招标解析、资质规则匹配、自查/草稿提示词、合规规则引擎、Word 导出
│   │   ├── rag/          # 切分、嵌入、向量检索、入库
│   │   ├── security.py   # JWT 与口令散列
│   │   └── timeutil.py   # 时区解析与兜底
│   ├── db/               # ORM 模型、异步会话、初始化
│   ├── schemas/          # Pydantic 出入参
│   ├── services/         # 审计、限流（memory / redis 双后端）
│   ├── static/           # Web 控制台（单文件，零构建）
│   ├── config.py         # 配置与生产校验
│   ├── logging_setup.py
│   └── main.py           # 应用装配
├── migrations/           # Alembic 迁移（版本化 schema）
├── eval/                 # 标书评测用例、报告与说明
├── scripts/              # 冒烟、UI 自检、导出/模型探针、压测、招标文件样例生成、容器入口
├── tests/                # pytest 端到端用例
├── docs/
│   ├── screenshots/      # 控制台、标书解析、资质自查、草稿与导出效果截图
│   └── learning/         # 学习路线、代码导读、踩坑记录、部署与面试材料
├── .github/workflows/    # CI：lint + SQLite 测试 + PostgreSQL/Redis 迁移与测试
├── alembic.ini
├── Dockerfile
├── docker-compose.yml
└── pyproject.toml
```

更细的分层、时序与数据模型见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 学习与面试材料

这个项目同时是一份可讲的工程案例，配套文档在 `docs/learning/`：

| 文档 | 内容 |
| --- | --- |
| [00-学习路线](docs/learning/00-学习路线.md) | 4 周学习计划、读码方法、STAR 讲述模板、后续增强路线 |
| [01-代码导读](docs/learning/01-代码导读.md) | 代码地图、一次请求的完整生命周期、6 个关键机制、12 个自测题 |
| [02-踩坑与决策记录](docs/learning/02-踩坑与决策记录.md) | 14 个真实问题的现象/定位/根因/修复，以及 7 条架构决策 |
| [03-部署上线手册](docs/learning/03-部署上线手册.md) | Nginx/SSE、systemd、Docker、K8s、PostgreSQL 迁移、压测数据、上线清单 |
| [04-面试问答](docs/learning/04-面试问答.md) | 25 个高频追问的参考答法，全部可指回代码 |

## 生产部署

```bash
cp .env.example .env                # 修改 SECRET_KEY / POSTGRES_PASSWORD / 模型配置
docker compose up -d --build        # postgres + redis + agent，entrypoint 自动 alembic upgrade head
```

要点：

- **数据库**：默认 PostgreSQL 17（`DATABASE_URL=postgresql+asyncpg://...`），连接池 `DB_POOL_SIZE`/`DB_MAX_OVERFLOW`；schema 由 Alembic 管理，`ENVIRONMENT=prod` 下不会自动建表
- **迁移**：容器启动时 `scripts/docker-entrypoint.sh` 先跑 `alembic upgrade head` 再启动应用；迁移失败会直接退出，避免"表结构不对但服务还在跑"
- **最小权限**：应用用只有 DML 权限的账号（如 `bidpilot`），迁移用 owner 执行；`AUTO_CREATE_TABLES=false` 时应用连建表都会失败，这是预期。迁移时设置 `MIGRATION_DATABASE_URL` 指向 owner 账号即可，建账号与授权的 SQL 见 [03-部署上线手册 4.6](docs/learning/03-部署上线手册.md)
- **限流**：`REDIS_URL` 存在时自动用 Redis 固定窗口，多副本共享计数；Redis 故障时自动降级为进程内限流并打一条告警，`/readyz` 会标记 `rate_limiter: redis (degraded)`
- 由网关/Ingress 终止 TLS；`SECRET_KEY` 使用 32 字节以上随机值，`ENVIRONMENT=prod` 会拒绝默认密钥与 `CORS_ORIGINS=*`
- 会话与消息已全部落库，服务本身无状态，可直接水平扩容
- 生产环境配置 `EMBEDDING_BASE_URL` 使用真实向量模型；本地哈希向量只适合开发与测试
- 配置 `HTTP_TOOL_ALLOWED_HOSTS` 白名单，禁止模型访问内网
- 采集 `/metrics` 接入 Prometheus；日志为单行 JSON，可直接进 ELK/Loki

不用容器也可以：`alembic upgrade head && uvicorn app.main:app --workers 2`（详见 [部署手册](docs/learning/03-部署上线手册.md)）。

已在真实环境验证（PG17 + Redis 7，局域网虚拟机）：`alembic upgrade head` 建 13 张表、`downgrade base → upgrade head` 可重复、用真实 PG 跑 `pytest` 69 passed、`/readyz` 显示 `database: ok` 与 `rate_limiter: redis`、Redis 中出现 `ratelimit:chat:<user>:<窗口>` 计数键，全链路（解析 25 条 → 规则 5 条 → 自查 → 草稿 9 条 → 合规 4 通过 1 不通过 → 导出 42.6 KB）通过。验证明细与踩坑见 [部署手册 4.5](docs/learning/03-部署上线手册.md)。

## 已知限制与路线图

- 迁移只维护了一条初始 revision；后续模型变更需要 `alembic revision --autogenerate` 并人工 review
- 控制台按纯文本渲染回答，未接入 Markdown 渲染；无刷新令牌与 SSO
- 文档重复上传会生成重复向量，后续可按内容哈希去重
- 标书模块目前是 P6（解析 + 资质库 + 自查 + 草稿 + 合规规则 + Word 导出 + 离线评测）：评测集 6 份（3 合成 + 3 真实），真实标书每份只标注 8–13 条关键条款，精确率只能看趋势；扫描件与复杂表格尚未覆盖
- 合规规则只覆盖最高限价、工期、有效期、质保、保证金五类数值约束，金额口径依赖模型抽取与"≤1000 视为万元"的兜底换算；复杂计价公式仍需人工
- 资质匹配是"词元覆盖率 + 精确率"的启发式打分，跨行业别名与隐含条件仍需人工复核；导出的 Word 是底稿，不含自动排版与签章
- 扫描件 PDF 没有 OCR；单份招标文件首版只解析前 24000 字，超长需先拆分
- Dockerfile / compose 已提供，但本机无 Docker 环境，未做镜像构建验证；CI 会在 PostgreSQL + Redis 服务上跑迁移与测试

## 许可

内部示例项目，按需取用。




