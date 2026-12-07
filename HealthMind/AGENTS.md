# HealthMind — AI 工作指南（导航）

> 本文件只做导航与理解，不新增规范；规范来源是根 [`AGENTS.md`](../AGENTS.md) 与 [`doc/README.md`](./doc/README.md)。行为、接口、配置与安全结论以源码、配置、契约与测试为准。

## 这个模块是什么

**AI 能力层（AI 编排服务）**（默认端口 `8100`）：管理分析任务、工作流版本、契约校验、Kafka 投递、MCP 工具授权和审计状态。六边形（端口/适配器）分层。

边界：
- owns：任务与 attempt 状态机、工作流 release 绑定、Agent run 编排、结果 JSON Schema 校验、Inbox/Outbox、MCP 工具授权与调用审计。
- not owns：用户健康记录、餐食记录、图片（Orion / NutriMemo）；Prompt、知识库、模型路由、vLLM 生命周期（Agent 运行端或部署平台）。

## 快速事实

| 项 | 值 |
|---|---|
| Gradle | `:healthmind` |
| 入口 | [`HealthMindApplication.kt`](./src/main/kotlin/cn/esuny/healthmind/HealthMindApplication.kt) |
| 端口 | `${HEALTHMIND_PORT:8100}` |
| 技术栈 | WebMVC + Spring AI MCP Server（`STREAMABLE`，端点 `/mcp`，spring-ai-bom 2.0.0）+ PostgreSQL（`healthmind` schema）+ Kafka + 自托管 LangGraph HTTP 后台 run |
| 配置来源 | [`application.yaml`](./src/main/resources/application.yaml)；Nacos `HealthMind_Application.yaml`；业务配置集中在 `healthmind.*`（[`HealthMindProperties.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/config/HealthMindProperties.kt)） |
| 迁移 | [`db/migration/`](./src/main/resources/db/migration/)：V1 schema（12 张表）、V2 稳定定义种子、V3 审计 action `tools_bound`、V4 清理旧运行数据并替换 Agent 字段（破坏性）、V5 持久化提交对账状态、V6 增加任务/attempt provenance、lease fencing 与工具 schema 快照、V7 为 capture context 增加 meal notes、V8 为该工具增加分析模式、图片阶段与已有菜品 |
| release 登记与提升 | [`db/manual/register_agent_release.sql`](./src/main/resources/db/manual/register_agent_release.sql)（psql 变量驱动；登记 candidate、快照活动工具 schema 并写审计）→ [`db/manual/promote_workflow_release.sql`](./src/main/resources/db/manual/promote_workflow_release.sql)（咨询锁 + candidate→production、旧 production→retired + 审计）——**手动脚本，不随 Flyway 自动执行** |
| 业务 API | 无 REST 业务 API、无 `openapi.yaml`；业务入口是 MCP `/mcp` |
| 保留期 | 结果与集成记录默认 30 天，任务与工具审计默认 180 天（`healthmind.*.retention`） |

## 代码地图（六边形分层）

| 层 | 位置 | 职责 |
|---|---|---|
| application | [`application/service/TaskExecutionService.kt`](./src/main/kotlin/cn/esuny/healthmind/application/service/TaskExecutionService.kt) | 认领任务 → 固定 thread 启动或只读对账 → 轮询 → 校验 → complete/fail |
| application | [`application/port/out/`](./src/main/kotlin/cn/esuny/healthmind/application/port/out/) | 出站端口：`AgentRunPort`、`InternalContextPort`、`TaskOutcomePort`；跨边界 outbox DTO 为通用类型 |
| application adapter | [`application/service/MealTaskAdapter.kt`](./src/main/kotlin/cn/esuny/healthmind/application/service/MealTaskAdapter.kt) | 仅在餐食边界转换捕获事件、上下文 manifest 和餐食完成/失败事件 |
| domain | [`domain/task/TaskModels.kt`](./src/main/kotlin/cn/esuny/healthmind/domain/task/TaskModels.kt) | `TaskExecution`、`AgentRunResult`、`FailureCategory`（TRANSIENT/PERMANENT/CONTRACT/TIMEOUT/CANCELLED） |
| infrastructure | [`infrastructure/database/TaskCommandRepository.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/database/TaskCommandRepository.kt) | inbox 接收、任务认领、完成/失败、outbox 写入（事务核心） |
| infrastructure | [`infrastructure/database/ToolInvocationRepository.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/database/ToolInvocationRepository.kt) | MCP 工具授权与 `ai_tool_invocations` 审计 |
| infrastructure | [`infrastructure/database/RecoveryAndRetentionJobs.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/database/RecoveryAndRetentionJobs.kt) | 卡死 publishing/超时 attempt 恢复（每分钟）、每日 03:20 清理 |
| infrastructure | [`infrastructure/agent/AgentRunClient.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/agent/AgentRunClient.kt) | 自托管 Agent Protocol HTTP 调用与错误分类 |
| infrastructure | [`infrastructure/http/InternalContextClient.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/http/InternalContextClient.kt)、[`oauth/ClientCredentialsTokenProvider.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/oauth/ClientCredentialsTokenProvider.kt) | 调 NutriMemo/Orion 内部接口的 M2M 客户端 |
| infrastructure | [`infrastructure/json/`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/json/) | `CanonicalJson`（键排序规范化 + SHA-256）、`JsonSchemaService`（networknt 校验） |
| infrastructure | [`infrastructure/messaging/HealthMindOutboxPublisher.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/messaging/HealthMindOutboxPublisher.kt) | outbox 发布（1s 轮询、`SKIP LOCKED`、指数退避封顶 5 分钟） |
| interfaces | [`interfaces/mcp/HealthMindMcpTools.kt`](./src/main/kotlin/cn/esuny/healthmind/interfaces/mcp/HealthMindMcpTools.kt) | MCP 工具：`nutrimemo.capture_context.get`、`orion.nutrition_context.get` |
| interfaces | [`interfaces/messaging/NutritionCaptureReadyListener.kt`](./src/main/kotlin/cn/esuny/healthmind/interfaces/messaging/NutritionCaptureReadyListener.kt) | Kafka 入口事件监听（手动 ack） |
| config | [`infrastructure/config/`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/config/) | `HealthMindProperties`、`SecurityConfig`（MCP 安全+RFC 9728 元数据）、`FlywayConfig`（独占 `healthmind` schema）、`HttpClientConfig` |

## 任务 → 读什么

餐前照缺失的永久失败映射见 `TaskExecutionService`；失败事件信封由 `MealTaskAdapter` 生成。
输入契约被拒绝时的事务回写见 `TaskCommandRepository`；数据库回归见 `HealthMindV6IntegrityIntegrationTest`。
分量延伸的 capture context v1.2 定义见 [V8 迁移](./src/main/resources/db/migration/V8__add_refinement_context_to_capture_context.sql)；
契约与摘要离线检查见 `HealthMindMigrationScriptTest`，旧 Release 快照隔离回归见 `AgentReleaseRegistrationIntegrationTest`。
运行时分流见 `MealTaskAdapter` 与 `InternalContextClient`；固定工具能力不足、同餐新事件与重投去重见 `HealthMindV6IntegrityIntegrationTest`。

| 你要做的事 | 先读 |
|---|---|
| 改任务状态机/重试 | [`domain/task/TaskModels.kt`](./src/main/kotlin/cn/esuny/healthmind/domain/task/TaskModels.kt) → [`infrastructure/database/TaskCommandRepository.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/database/TaskCommandRepository.kt) → [`application/service/TaskExecutionService.kt`](./src/main/kotlin/cn/esuny/healthmind/application/service/TaskExecutionService.kt) |
| 改 Agent 调用 | [`infrastructure/agent/AgentRunClient.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/agent/AgentRunClient.kt) + [`doc/agent-runtime.md`](./doc/agent-runtime.md) |
| 改 MCP 工具/授权 | [`interfaces/mcp/HealthMindMcpTools.kt`](./src/main/kotlin/cn/esuny/healthmind/interfaces/mcp/HealthMindMcpTools.kt) → [`infrastructure/database/ToolInvocationRepository.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/database/ToolInvocationRepository.kt) → [`infrastructure/config/SecurityConfig.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/config/SecurityConfig.kt) |
| 改结果契约/校验 | [`infrastructure/json/JsonSchemaService.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/json/JsonSchemaService.kt) + [../integration-contracts/AGENTS.md](../integration-contracts/AGENTS.md) + [`doc/agent-runtime.md`](./doc/agent-runtime.md) |
| 改事件进出 | [`interfaces/messaging/NutritionCaptureReadyListener.kt`](./src/main/kotlin/cn/esuny/healthmind/interfaces/messaging/NutritionCaptureReadyListener.kt)、[`infrastructure/messaging/HealthMindOutboxPublisher.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/messaging/HealthMindOutboxPublisher.kt) |
| 发布新工作流版本 | [`db/manual/register_agent_release.sql`](./src/main/resources/db/manual/register_agent_release.sql) → [`db/manual/promote_workflow_release.sql`](./src/main/resources/db/manual/promote_workflow_release.sql)（手动 psql 脚本；登记复制活动工具 schema 快照，提升使用咨询锁并写审计） |
| 排查链路卡住 | [../HealthMindControl/doc/analysis-chain.md](../HealthMindControl/doc/analysis-chain.md) 的「故障定位顺序」+ [`RecoveryAndRetentionJobs.kt`](./src/main/kotlin/cn/esuny/healthmind/infrastructure/database/RecoveryAndRetentionJobs.kt) |

## 关键事实与易错点

- **任务状态机**：`ai_tasks.status ∈ {queued, running, succeeded, failed, cancelled, expired}`（V1 CHECK 约束）；代码实际写入路径是 `queued → running → succeeded/failed`，可重试失败回 `queued`（退避 `5s × 2^(n-1)`，封顶 20s，加 0–1s 抖动）。`expired`/`cancelled` 在 schema 存在但**当前代码无写入路径**，不要据此假设行为。
- **attempt 状态**：`{pending, running, succeeded, failed, timed_out, cancelled}`；超时由固定 release 的 `timeout_seconds` 决定，恢复任务只处理最新 attempt。运行中任务数量受 `agent.max-in-flight` 限制。
- **MCP 双层授权**：JWT 层（`SecurityConfig`）要求 issuer + audience `healthmind-mcp` + `azp == langgraph-healthmind`，并发布 RFC 9728 protected resource metadata（scope `healthmind.tool.nutrimemo.capture-context.read`、`healthmind.tool.orion.nutrition-context.read`）；工具层（`ToolInvocationRepository.authorizeAndStart`）要求任务/attempt 为 running、release 已绑定该工具、调用方 scope 与 `allowed_scope` 匹配、未超 `max_calls`，随后写 `ai_tool_invocations`（含请求/响应 sha256 审计）。业务参数只能有 `taskId`/`attemptId`；稳定 UUID `tool_call_id` 来自 MCP `_meta`，同键同请求复用 invocation 且不重复占额度，同键异请求拒绝，同键处理中不并发读取。
- **Release 固定语义**：接收事件时固定当时的 production Workflow Release；运行中和重试任务不切换到新版本。改任务流程时不要引入"实时取最新版本"。
- **Agent 调用细节**：attempt ID 是固定 thread ID；每 attempt 同时最多一个 pending/running attempt。HealthMind 要求 Thread 创建/读取响应同时返回 `thread_id` 与 `metadata.task_id/attempt_id`，共享契约位于 `integration-contracts/src/main/resources/agent-protocol/v1/`。首次 `POST /threads/{attempt_id}/runs` 前持久化 `submitting`；响应不明时只用 `GET /threads/{attempt_id}/runs` 对账，不盲目再次启动；已知 run 经 `GET /runs/{run_id}` 轮询，成功后用 `/wait` 取结果。attempt lease 的 owner/version fence 所有写入；已过期 worker 的迟到结果不得覆盖新 owner。输入只有 `task_id`/`attempt_id`/`trace_id`；详见 [`doc/agent-runtime.md`](./doc/agent-runtime.md)。
- **Agent 地址**：默认仅 HTTPS 或 loopback HTTP；可信容器网络需非 loopback HTTP 时显式设置 `HEALTHMIND_AGENT_ALLOW_INSECURE_HTTP=true`，配置变更后重启 HealthMind。
- **认证**：HealthMind 使用 Authentik `client_credentials` 访问 Agent，Agent 使用独立服务身份访问 MCP；密钥只从环境或 Nacos 注入。
- **Inbox 幂等**：`TaskCommandRepository.accept` 用 `ON CONFLICT DO NOTHING`；同 event ID 且同 payload digest 是幂等重投，不同 digest 是冲突而非静默忽略；同事务新建 `queued` 任务并把 inbox 标 `processed`；无 production release 时抛异常，listener `nack(30s)` 延迟重试。
- **V6 数据完整性**：升级前停止 HealthMind。V6 不改写 V1–V5；若发现多活动 attempt、无法映射的成功结果或 production 工具 schema 漂移，会报告具体 ID 并中止。lease 过期不代表可重发 run，旧 `running` attempt 只允许只读对账；result 必须指向成功 attempt 的 task/release/run provenance。过期清理按保留依赖顺序显式删除，outbox 未发布或 retention 未到期的记录受触发器保护。
- **结果哈希**：`CanonicalJson` 对键排序后 SHA-256，用于 result hash 与工具调用审计；改输出结构时注意规范化不受字段顺序影响。
- **异常终态**：可解析但违反 pin release input schema 的 capture-ready 必须形成 failed task 与 failed outbox；无法解析的信封进入 capture-ready DLT。不能只写 inbox failed 后 ack。

## 接口与契约

- MCP：`/mcp`（STREAMABLE）；工具 `nutrimemo.capture_context.get`、`orion.nutrition_context.get`。
- 其他端点：Actuator（health/info/metrics/prometheus）、`/.well-known/oauth-protected-resource/**`。
- Kafka：消费物理 topic `nutrition-capture-ready`（`nutrition.capture.ready.v1`，消费组 `healthmind-nutrition-v1`），以事件 ID 去重。输出按固定模式分流为 `nutrition-analysis-completed` 或 `nutrition-portion-refinement-completed`。失败使用 `nutrition-analysis-failed`；只有全量任务可走 `nutrition-analysis-review-required`。所有输出的分区键均为 captureSessionId。
- 事件契约单一来源：[../integration-contracts/AGENTS.md](../integration-contracts/AGENTS.md)。

## 测试与验证

测试目录导航：[`src/test/AGENTS.md`](./src/test/AGENTS.md)。

```bash
./gradlew :healthmind:test
./gradlew :healthmind:bootRun   # 需要 PostgreSQL、Kafka、Nacos、Authentik 与自托管 Agent
```

- 测试在 [`src/test/kotlin/cn/esuny/healthmind/`](./src/test/kotlin/cn/esuny/healthmind/)：迁移（脚本 + PostgreSQL 17 集成，默认 Testcontainers；也可显式配置 `HEALTHMIND_TEST_JDBC_URL` 等测试专用变量）、V6 provenance/lease/outbox/tool 幂等、OAuth 元数据、Agent 客户端（MockWebServer）、JSON 规范化与 schema、Kafka 监听。修改 MCP 授权时同步考虑补充 MCP 边界测试。
- Agent Protocol Kotlin 测试读取 `integration-contracts/src/main/resources/agent-protocol/v1/` 共享夹具；不得使用与 Python 运行端不同的本地 mock 响应。
- 测试依赖：MockK、Testcontainers、MockWebServer。

## 相关文档

- [README.md](./README.md) — 模块根兼容入口（指向 `doc/README.md`）。
- [doc/README.md](./doc/README.md) — 模块公开大体说明（工具表、事件与保留期）。
- [../AGENTS.md](../AGENTS.md) — 仓库规范、阅读导航与项目背景（HealthMind 是通用 AI 能力层）。
- 链路对端：[../NutriMemo/AGENTS.md](../NutriMemo/AGENTS.md)、[../Orion/AGENTS.md](../Orion/AGENTS.md)、[../integration-contracts/AGENTS.md](../integration-contracts/AGENTS.md)。
- 链路状态与排障：[../HealthMindControl/doc/analysis-chain.md](../HealthMindControl/doc/analysis-chain.md)。
- 私有：`doc-project/`（历史背景与 m2m 时序，不提交）；`docp/`（若存在，只读参考、不写入）。
