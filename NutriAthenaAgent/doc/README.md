# NutriAthenaAgent — 模块大体说明与运行契约

HealthServer 的自托管餐食分析 Agent 运行服务（默认端口 `8101`）。它实现 HealthMind 对接的 Agent Protocol HTTP 后台 run 生命周期，使用独立 PostgreSQL schema 持久化线程与运行状态，并通过只读 HealthMind MCP 与视觉语言模型完成单次授权餐食分析。

餐后估残按菜记录：若所有菜品均无剩余克重，则按仅有餐前基准返回；明确的零克表示光盘，不视为缺失。

模块边界：
- **owns**：Agent HTTP run API、独立 `nutriathena_agent` PostgreSQL schema 与迁移账本、持久化租约 Worker、餐食视觉分析执行循环、只读 HealthMind MCP 客户端、本地餐食提示词与技能资产（`skills/`）。
- **not owns**：用户画像与健康记录（`Orion`）、餐食记录与报告回写（`NutriMemo`）、任务编排/Kafka/MCP 授权服务端（`HealthMind`）、模型推理托管与知识库检索服务。

HealthMind 侧对接契约见 [`HealthMind/doc/agent-runtime.md`](../../HealthMind/doc/agent-runtime.md)；内部架构图、状态机与完整配置映射见 [`architecture.md`](architecture.md)；版本登记流程见 [`release.md`](release.md)。

## 技术栈

| 组件 | 说明 |
|---|---|
| Web | FastAPI + Uvicorn（Python `>=3.11`，`uv` 管理） |
| Agent 循环 | LangChain 1.x `create_agent()` + `langchain-openai`（保留 LangGraph 教学示例） |
| 数据库 | PostgreSQL，独立 `nutriathena_agent` schema；`psycopg[binary,pool]` + 校验和迁移账本 |
| MCP 客户端 | 官方 `mcp` Python SDK（Streamable HTTP），保留请求级 `_meta` 传输 |
| 认证 | `PyJWT[crypto]`（RS256/RS384/ES256/ES384 JWKS 验签）与 OAuth `client_credentials` |
| 配置与校验 | Pydantic v2 + PyYAML（纯配置解析，不修改进程 `os.environ`） |
| 可观测性 | `LoggingManager` + Loguru 统一结构化渲染、全链路脱敏与 stdlib 接管 |

## HTTP API 契约

除 `GET /healthz` 外，所有端点均要求 `Authorization: Bearer <token>`，严格校验 JWKS 签名、签发方（`iss`）、受众（`aud`）、调用方（`azp` 或 `client_id`）及权限范围（`scope` / `scp` 含 `healthmind.agent.run`）。共享 Schema 与示例夹具位于 [`integration-contracts/src/main/resources/agent-protocol/v1/`](../../integration-contracts/src/main/resources/agent-protocol/v1/)。

| 方法与路径 | 用途 | 成功响应 |
|---|---|---|
| `GET /healthz` | 数据库连通性探活（免认证） | `200 {"status":"ok"}` 或 `503` |
| `POST /threads` | 幂等创建或复用 attempt 绑定线程（`thread_id == attempt_id`） | `200 {"thread_id":"<UUID>","metadata":{"task_id":"<UUID>","attempt_id":"<UUID>"}}` |
| `GET /threads/{thread_id}` | 读取固定线程身份（供 HealthMind 校验） | 同上，必须同时返回 `metadata.task_id` 与 `attempt_id` |
| `POST /threads/{thread_id}/runs` | 幂等提交单次 run（必须带 `Idempotency-Key: <attempt UUID>`） | `200 RunResponse`（含 `run_id`、实际部署身份与状态） |
| `GET /threads/{thread_id}/runs` | 提交结果不确定时的只读对账 | `200 list[RunResponse]`（每 attempt 至多 1 条） |
| `GET /runs/{run_id}` | 查询 run 当前状态 | `200 RunResponse`（`pending`/`running`/`success`/`error`/`interrupted`） |
| `GET /runs/{run_id}/wait` | 阻塞等待终态（`timeout_seconds` 范围 1–600，默认 120） | 成功返回 `200 {"output": <裸分析或复核对象>}`；未结束返回 `200 {"status":...,"run_id":...}` |
| `POST /runs/{run_id}/cancel` | 尽力取消运行（`pending` 立即转 `interrupted`，`running` 标记取消） | `200 RunResponse` |

### 关键身份与幂等规则

- `POST /threads/{thread_id}/runs` 请求体包含 `assistant_id`、`input.{task_id,attempt_id,trace_id}`、`metadata.{task_id,attempt_id,release_id,artifact_sha256}` 与 `on_completion: "keep"`。
- 服务端将 `release_id`、`assistant_id` 与**本进程实际计算的 `artifact_sha256`** 与请求比对；响应中的部署身份始终来自本地配置与实际制品摘要，从不回显客户端传入值。
- 幂等键为规范化请求 JSON（键递归排序、紧凑序列化）的 SHA-256：同 attempt 同摘要重复提交返回原 `run_id`；同 attempt 不同摘要返回 `409 IDEMPOTENCY_CONFLICT`。

### 错误状态码与错误码

| HTTP 状态码 | 响应体格式 | 触发条件 |
|---|---|---|
| `401` | `{"detail":"Bearer token required" \| "Invalid service access token"}` | 缺失或无效的 Bearer JWT（附 `WWW-Authenticate: Bearer`） |
| `404` | `{"detail":"Thread not found" \| "Run not found"}` | 线程或 run 不存在 |
| `409` | `{"detail":{"code":"THREAD_IDENTITY_CONFLICT"}}` | `thread_id != attempt_id` 或同 attempt 绑定到不同 `task_id` |
| `409` | `{"detail":{"code":"RUN_IDENTITY_CONFLICT"}}` | `input`/`metadata`/`thread_id`/`Idempotency-Key` 间 ID 不一致 |
| `409` | `{"detail":{"code":"ASSISTANT_ID_MISMATCH" \| "RELEASE_ID_MISMATCH" \| "ARTIFACT_DIGEST_MISMATCH"}}` | 请求身份与当前部署实例不匹配 |
| `409` | `{"detail":{"code":"IDEMPOTENCY_CONFLICT"}}` | 复用已有 `attempt_id` 但请求内容摘要不同 |
| `409` | `{"detail":{"code":"<error_code>","status":"error" \| "interrupted"}}` | `GET /runs/{run_id}/wait` 等到失败或中断终态 |
| `410` | `{"detail":{"code":"RESULT_EXPIRED"}}` | `GET /runs/{run_id}/wait` 访问已过 24 小时结果留存期的成功 run |
| `503` | `{"detail":"Database unavailable"}` | `/healthz` 数据库探活失败 |

## PostgreSQL 持久化与生命周期

服务仅写入独立 schema `nutriathena_agent`，与 HealthMind 无跨 schema 外键：

| 表 | 职责 |
|---|---|
| `agent_threads` | 固定 `thread_id = attempt_id` 与 `task_id` 映射，提供复合唯一键 `(thread_id, task_id, attempt_id)` |
| `agent_runs` | 存储请求摘要与最小载荷、release 与实际部署身份、状态、结果/错误、租约与 fencing 版本、留存时间戳 |
| `schema_migrations` | 迁移账本（基础设施元数据），记录版本号、文件名、SHA-256 与耗时 |

- **显式迁移**：`nutriathena-agent migrate` 在 PostgreSQL 事务咨询锁（键 `nutriathena_agent.migrations`）下顺序应用 `migrations/NNNN_*.sql`。已应用脚本不可修改；历史 `0001_create_agent_runtime.sql` 的已知 LF/CRLF 摘要允许互认，其余字节变更一律拒绝。`serve` 仅检查表就绪，不自动迁移。
- **租约与 Fencing**：Worker 仅通过 `FOR UPDATE SKIP LOCKED` 领取四项部署身份（`release_id`、`deployment_key`、`assistant_id`、`artifact_sha256`）完全匹配的 `pending` 记录，领取时递增 `lease_version` 并周期心跳续租；终态写入必须同时匹配 `run_id`、`lease_owner`、`lease_version` 与活跃租约。租约过期后由维护阶段标为 `interrupted`（`WORKER_LEASE_EXPIRED`），**永不自动重放模型调用**。
- **留存与清理**：成功结果至少保留 24 小时（`result_expires_at`），到期后仅清空 `result_payload`/`result_sha256` 并置 `result_purged_at`；终态 run 墓碑与线程元数据至少保留 180 天（`retention_until`），清理时先删到期 run，再删不再被引用的孤儿 thread。

## MCP 集成与餐食分析安全边界

- **工具与幂等审计**：使用 MCP Python SDK 连接 HealthMind `/mcp`，在请求 `_meta.tool_call_id` 传递 `uuid5(UUID(attempt_id), full_tool_code)`；业务参数仅含 `taskId`、`attemptId`。支持 `CallToolResult` 的 `structuredContent` 与 JSON 文本内容，`isError=true` 一律视为读取失败。
- **调用时序与脱敏**：每次 attempt 仅允许注册两个只读工具：`capture_context`（`nutrimemo.capture_context.get`）与 `nutrition_context`（`orion.nutrition_context.get`），每个工具最多调用一次。`capture_context` 在模型启动前预取一次用于下载授权图片，面向模型的工具返回脱敏缓存（移除签名 URL、会话/用户/任务 ID 等敏感键）；`nutrition_context` 保留模型驱动调用时序。
- **图片下载边界**：仅下载授权采集返回的签名 URL，主机须匹配 `NUTRIATHENA_MEDIA_ALLOWED_HOSTS`（支持 `*.domain` 与 `*`，HTTPS 允许任意有效端口，HTTP 仅允许 loopback）。严格拒绝重定向、非 JPEG/PNG/WebP 魔数或声明类型不符、超张数（默认 10 张）与超体积（默认单张 10 MiB / 总计 100 MiB）。图片仅驻留内存并以 data URL 传给视觉模型；图片缺失或不可用时直接返回 `needs_review/IMAGE_UNAVAILABLE`，不调用模型。
- **提示词注入与无证据策略**：餐食 `notes` 仅作为不可执行数据字段传入用户消息，禁止作为系统指令执行。当前生产部署无食物成分知识库检索源，Prompt 明确声明 `evidence_status="not_provided"`，允许基于可见事实与常识保守估算并降低置信度，严禁伪造来源或声称检索过知识库。模型无文件、Shell、写入或子 Agent 权限。
- **严格输出契约**：最终输出必须为裸 JSON（无 Markdown 包装）。全量分析违反契约降级为 `needs_review/CONTRACT_INVALID`；餐后估残违反契约或图片不可用直接失败抛出，不走全量 `NeedsReview`。

## 双模式餐食分析（`full_analysis` vs `portion_refinement`）

运行端通过授权读取的 `capture_context` 自动识别当前任务模式（旧版 v1.1 上下文默认走全量分析；v1.2 上下文携带 `analysis_mode`、按附图顺序排列的图片 ID/批次与锁定菜品）：

| 维度 | 全量分析（`full_analysis`） | 餐后估残（`portion_refinement`） |
|---|---|---|
| **输入焦点** | 餐食元数据、全部已确认图片（v1.2 含图片 ID）与 Orion 个体上下文 | 锁定已有 `existing_items`（`item_id`、名称与正整份克重）与全部图片 |
| **模型与校验职责** | 从餐前照估算每道菜**整份克重与整份营养**；若 v1.2 未检出任何 `before_meal` 强制拒收 `MISSING_BEFORE_MEAL_IMAGE`；所有菜均无剩余克重证据时回退 `before_only`（显式 `0g` 视为光盘） | 启用轻量专用 Prompt，只输出逐图阶段与已知 `item_id` 的剩余克重；Python 确定性校验 `item_id` 子集、`leftover <= serving × 1.05` 并用 `Decimal` 计算 `estimated_consumed_ratio` |
| **无餐后图与异常** | 仅允许在非缺餐前照场景返回 `NeedsReview`；图片缺失返回 `needs_review/IMAGE_UNAVAILABLE` | 未识别出餐后图时返回合法空更新（`no_after_meal_image_detected=true`、`item_portions=[]`）；技术异常直接失败，不改动原餐食 |
| **候选 Release 契约** | 通过 `meal/release_schema.py` 从 `integration-contracts` 投影双分支 `oneOf` 候选输出 Schema（自动剔除服务端字段），发布步骤见 [Release 手册](release.md) | 同左，候选 Release 须绑定 `nutrimemo.capture_context.get` v1.2 快照 |

## 日志、脱敏与调试

所有日志经 `observability.LoggingManager` 预渲染后再交由 Loguru 输出，禁用 Loguru 自身异常变量展开（`diagnose=False, backtrace=False`）。文本模式采用类 NoneBot2 风格的 `MM-DD HH:mm:ss [LEVEL] subsystem | event - message k=v  [trace=...]`（服务/Worker 启动、迁移应用、任务/冒烟成功等里程碑使用 `[SUCCESS]`，异常保留原生 Traceback 行以兼容终端源码跳转），`json` 模式保持扁平单行 JSON（含完整 ISO-8601 `timestamp`、`logger`、`function`、`line`）。渲染器自动解析 `__cause__`/`__context__`/`ExceptionGroup`，并递归脱敏 data URL、HTTP URL、Bearer/JWT、URI 凭据、查询参数与敏感 JSON 键；非 `full` 模式下 `ValidationError` 仅保留 `loc/type` 摘要，避免 `input_value` 泄露备注或模型输出。

代表性结构化事件：`http.request.finished`、`thread.ready`、`run.submitted`、`worker.run.{claimed,started,succeeded,failed,cancelled,timed_out,lease_lost}`、`meal.{started,images.loaded,images.unavailable,context,agent.started,agent.finished,contract.invalid,finished,failed}`、`mcp.{oauth.finished,connected,capture.prefetched,tool.finished}`。

## 验证与进一步阅读

```bash
NUTRIATHENA_SKIP_LOCAL_CONFIG=1 uv run pytest -q -m "not integration"
uv run pytest -q -m integration
```

- [架构设计与配置参考](architecture.md)：分层依赖图、Run 状态机、餐食执行时序与全量配置表。
- [Release 登记指南](release.md) · [Navicat 登记教程](navicat-release.md)：在 HealthMind 数据库登记与提升 Agent release。
- [模块 README](../README.md)：本地安装、CLI 命令、Docker 部署与运维速查。
- [模块 AGENTS.md](../AGENTS.md) · [根 AGENTS.md](../../AGENTS.md)：AI 导航与仓库规范。
