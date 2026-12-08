# HealthMind — 模块大体说明

HealthServer 的通用 AI 编排与授权服务（默认端口 `8100`）。负责管理分析任务、工作流版本（Release）、契约校验、Kafka 收发、MCP 工具双层授权与审计状态。

**职责边界**：HealthMind 不拥有用户健康记录、餐食与图片数据、Prompt、知识库或模型生命周期；这些分别归属 `Orion`、`NutriMemo` 与自托管运行端 `NutriAthenaAgent`。

---

## 技术栈与安全边界

| 组件 | 说明 |
|---|---|
| Web | Spring WebMVC |
| MCP | Spring AI MCP Server（`STREAMABLE`，端点 `/mcp`） |
| 数据库 | PostgreSQL，`healthmind` schema（Flyway 管理，当前至 V8） |
| 消息 | Kafka，inbox / outbox 事务模式 |
| 工作流 | 通用任务状态机 + 自托管 Agent HTTP 后台 run 与持久化轮询 |
| 认证 | Authentik OIDC Resource Server 与 M2M `client_credentials` |

- 所有服务地址、issuer 与凭据经环境变量或 Nacos 注入。Agent 部署地址通过 `agent_deployment_key` 本地映射，不从数据库拼接 URL。
- 默认仅允许 HTTPS 或 loopback HTTP；可信容器网络需显式配置 `HEALTHMIND_AGENT_ALLOW_INSECURE_HTTP=true` 并重启生效。

---

## 双模式任务调度与事件路由

任务通用状态机为 `queued → running → succeeded / failed`（可重试失败按指数退避回队）。接收 `nutrition.capture.ready.v1` 时即固定当时的 `production` Release 与 `analysis_mode`，运行中与重试任务不切换版本，重复投递幂等去重。

| 维度 | 全量分析（`full_analysis`，缺省默认） | 餐后估残（`portion_refinement`） |
|---|---|---|
| **采集工具要求** | 兼容 v1.0 / v1.1 / v1.2；按固定 Release 快照透传能力标志 | 强制要求固定 Release 绑定 **`nutrimemo.capture_context.get` v1.2** 快照；缺失时直接生成带模式的失败事件，不启动 Agent |
| **成功校验与发件** | 同时通过 Release `output_schema` 与完成事件契约 → 发布 `nutrition.analysis.completed.v1` | 同上双契约校验（不含名称和整份营养，无餐后照亦可正常完成）→ 发布独立通道 `nutrition.portion_refinement.completed.v1`（topic `nutrition-portion-refinement-completed`） |
| **复核与缺餐前照** | 缺餐前照（`MISSING_BEFORE_MEAL_IMAGE`）发不可重试永久失败；其他需人工判断发 `review_required` | 任何复核请求、运行或契约异常统一走 `nutrition.analysis.failed.v1`（带 `analysis_mode=portion_refinement`），不触发主餐食复核 |

- 可解析但违反输入 Schema 的事件在同一事务内生成最小失败任务与失败 outbox；无法解析的信封立即进入 DLT；数据库等瞬态异常走有限重试。
- 餐食特定逻辑集中在 `MealTaskAdapter`，核心执行与仓储保持任务类型无关。

---

## MCP 工具与双层授权

| 工具 | 用途 |
|---|---|
| `nutrimemo.capture_context.get` | 读取已确认图片、餐次元数据、备注（v1.1+）与批次/阶段/锁定菜品（v1.2+） |
| `orion.nutrition_context.get` | 读取经授权的最小营养健康上下文 |

- **只读与最小授权**：调用方不能自选用户、会话或餐次，工具仅返回当前 `task` / `attempt` 授权范围的数据。
- **双层校验**：JWT 层验签并核对 `iss` / `aud` / `azp`；工具层再校验任务处于 `running`、Release 已绑定该工具、scope 匹配且未超额，并记入 `ai_tool_invocations`。
- **幂等调用键**：以 MCP `_meta.tool_call_id`（稳定 UUID）防重——同键不同参拒绝、处理中返回可重试冲突、终态重放可复读只读结果且不扣额度。
- **快照隔离**：登记 Release 时将活动工具的请求/响应 Schema 与摘要固化到 Release 绑定中，运行时只看固定快照，不受后续全局升级影响。

---

## 数据库迁移、Release 与保留策略

| 迁移版本 | 关键变化 |
|---|---|
| **V4** | 一次性破坏性切换：清空旧运行记录与旧提供方字段，保留任务类型与工具定义 |
| **V5** | 新增 Agent 提交对账状态，防止提交响应丢失后重复启动 run |
| **V6** | 追加复合 provenance、attempt 租约 fencing、工具重放计数与 Release 工具快照（不清空数据） |
| **V7** | 为活动采集工具响应 Schema 增加可空 `notes`（v1.1） |
| **V8** | 将活动采集工具响应 Schema 升级至 **v1.2**（图片 ID、批次、可空阶段及条件必填 `existing_items`），**既有 Release 绑定快照不变** |

- **升级注意**：升级前须停止 HealthMind 并备份 `healthmind` schema；若检测到异常活动 attempt、缺失 provenance 或工具版本倒挂，迁移会中止报错供人工核对，不会静默删改。
- **人工登记与晋升**：本服务不自动登记或晋升 Release；手动脚本位于 `src/main/resources/db/manual/register_agent_release.sql` 与 `promote_workflow_release.sql`（旧 HMC 版本管理页面尚未适配新 Agent，请勿通过 HMC 操作）。
- **留存期限**：结构化结果与集成记录默认保留 30 天，任务与工具审计默认保留 180 天。

---

## 代码位置与验证

- `application/`：任务执行服务与出站端口。
- `domain/task/`：通用任务领域模型。
- `infrastructure/database/`、`infrastructure/agent/`、`infrastructure/http/`：持久化、恢复、Agent 客户端与内部上下文客户端。
- `infrastructure/messaging/`、`interfaces/messaging/`、`interfaces/mcp/`：outbox、Kafka listener 与 MCP 端点。

```bash
./gradlew :healthmind:test
./gradlew :healthmind:bootRun
```

`bootRun` 需要 PostgreSQL、Kafka、Nacos、Authentik 与已登记为 `production` 的自托管 Agent 部署（无生产 Release 时不接收新任务）。

## 进一步阅读

- [Agent 运行端契约](./agent-runtime.md) · [餐食分析全链路](../../HealthMindControl/doc/analysis-chain.md)
- [模块 AGENTS.md](../AGENTS.md) · [事件契约](../../integration-contracts/doc/README.md) · [根 AGENTS.md](../../AGENTS.md)
