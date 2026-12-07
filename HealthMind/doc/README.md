# HealthMind — 模块大体说明

HealthServer 的 AI 编排服务（默认端口 `8100`）。它管理分析任务、工作流版本、契约校验、Kafka 投递、MCP 工具授权和审计状态。

HealthMind 不拥有用户健康记录、餐食记录、图片、Prompt、知识库、模型路由或 vLLM 生命周期；这些属于 Orion、NutriMemo 与自托管 Agent 运行端。

## 技术栈

| 组件 | 说明 |
|---|---|
| Web | Spring WebMVC |
| MCP | Spring AI MCP Server，`STREAMABLE`，端点 `/mcp` |
| 数据库 | PostgreSQL，`healthmind` schema；Flyway 管理结构 |
| 消息 | Kafka，inbox / outbox 模式 |
| 工作流 | 通用任务状态机与自托管 LangGraph HTTP 运行端；后台 run + 持久化轮询 |
| 认证 | Authentik OIDC Resource Server 与 M2M client credentials |

所有服务地址、issuer 和凭据均由环境变量或 Nacos 注入。Agent 部署地址由配置中的部署 key 映射，不从数据库字段拼接任意 URL。默认仅允许 HTTPS 或 loopback HTTP；可信容器网络可通过 `HEALTHMIND_AGENT_ALLOW_INSECURE_HTTP=true` 显式允许其他 HTTP 地址，变更后需重启。

## MCP 工具

| 工具 | 用途 |
|---|---|
| `nutrimemo.capture_context.get` | 读取已确认图片、餐次元数据与可空用户备注；备注能力按固定 release Schema 版本返回 |
| `orion.nutrition_context.get` | 读取经授权的最小营养健康上下文 |

V8 只把活动的采集响应契约升级为 v1.2：每张图片带 ID、上传批次与可空的 AI 阶段；
`full_analysis` 的 `existing_items` 为空，`portion_refinement` 则提供至少一个带 ID、名称及正数整份克重的锁定菜品。
已有 Release 的工具绑定与 Orion 定义不变。此迁移不实现运行时透传，也不登记或晋升 Release；
应等上下文生产端和消费端均支持 v1.2 后再启用新绑定。

工具调用以任务和 attempt 作为上下文；调用方不能自由指定用户、采集会话或餐次。工具仅返回当前任务授权范围内的数据。MCP `_meta.tool_call_id` 是稳定 UUID 幂等键：同键不同请求会拒绝，同键请求仍在处理时返回可重试的 in-progress，同键终态重试可重新读取只读上下文且不再占用调用额度。release 会快照工具的请求/响应 schema，运行时不读取后续修改的全局 schema。

授权分两层：JWT 层校验 issuer、audience 与 Agent 调用方 `azp`，工具层再校验任务处于 running、release 已绑定该工具、scope 匹配且未超调用上限，并写入 `ai_tool_invocations` 审计。

通用任务状态为 `queued → running → succeeded / failed`，可重试失败按指数退避回到 `queued`；工作流版本在事件接收时固定，运行中和重试任务不切换新版本。餐食事件字段、上下文 manifest 与完成/失败事件由 `MealTaskAdapter` 处理；执行服务与仓储只使用通用 task type、manifest 和 outcome port。

## 事件与工作流

- 消费 `nutrition.capture.ready.v1`，并发布 `nutrition.analysis.completed.v1`、`nutrition.analysis.failed.v1` 或 `nutrition.analysis.review_required.v1`。
- 接收事件时固定当时的 production Workflow Release；运行中和重试任务不切换到新版本。
- Release 登记与提升脚本分别位于 `src/main/resources/db/manual/register_agent_release.sql` 和 `promote_workflow_release.sql`。登记时会把活动工具定义的请求/响应 schema 版本、JSON 与摘要复制到 release 工具绑定，供 V6 及运行时固定使用。部署 key 对应不可变的运行端制品，不应指向新构建。V6 固化 release、task、attempt、result 的复合 provenance；attempt lease 与 outbox claim 都以递增版本 fencing。
- 结构化结果和集成记录默认保留 30 天，任务与工具审计默认保留 180 天。
- `needs_review` 是独立业务终态；技术异常、输入/输出契约错误和传输耗尽使用 failed。可解析但违反 input schema 的 capture-ready 会关联本次选定的 Release，并在同一事务生成失败任务和失败事件；无法解析的信封进入 DLT。
- 不可恢复 capture-ready 契约错误立即进入 DLT；数据库等普通异常先按 Spring Kafka 错误处理器有限重试。

## 代码位置

- `application/`：任务执行服务和出站端口。
- `domain/task/`：任务领域模型。
- `infrastructure/database/`：任务、工具调用、恢复和保留策略。
- `infrastructure/agent/`、`infrastructure/http/`：Agent 运行端与内部上下文客户端。
- `infrastructure/messaging/`、`interfaces/messaging/`：outbox 和 Kafka listener。
- `interfaces/mcp/`：HealthMind MCP 工具。

## 验证

```bash
./gradlew :healthmind:test
./gradlew :healthmind:bootRun
```

`bootRun` 需要 PostgreSQL、Kafka、Nacos、Authentik，以及登记在 release 中的自托管 Agent 部署。没有生产 release 时不会接收新 AI 任务。

V4 迁移是一次性破坏性切换：清空 HealthMind 的旧运行记录（含 inbox/outbox、release、任务、attempt、工具调用），删除旧提供方字段；V5 增加 Agent 提交对账状态。它们保留任务类型和工具定义。V6 仅追加约束、租约、审计重放计数与 release 工具 schema 快照，不清空数据；V7 为 capture context 的 MCP response schema 增加可空 meal notes。升级前须停止 HealthMind 并备份 `healthmind` schema。迁移发现多个活动 attempt、成功记录缺少 run provenance 或 production 工具定义晚于 release 时会中止并报告标识，须先人工核对，不会自动挑选、升级 schema 或删除记录。迁移不更改 NutriMemo、Kafka 消费位点或其他模块；旧事件不会自动重新消费。当前 HMC 的旧版本管理界面尚未适配 Agent release，本轮不修改 HMC。详见 [Agent 运行端契约](./agent-runtime.md)。

餐食分析的 `MISSING_BEFORE_MEAL_IMAGE` 表示缺餐前照片，发布不可重试的永久失败事件；
其余需要人工判断的识别结果仍走复核事件。

## 进一步阅读

- [模块 AGENTS.md](../AGENTS.md)：AI 导航（任务 → 读什么、状态机与重试、MCP 双层授权、Agent 调用细节）。
- [根 AGENTS.md](../../AGENTS.md)：仓库规范、阅读导航与项目背景（HealthMind 是通用 AI 能力层）。
- [NutriMemo/AGENTS.md](../../NutriMemo/AGENTS.md) 与 [integration-contracts/doc/README.md](../../integration-contracts/doc/README.md)：链路对端与事件契约。
