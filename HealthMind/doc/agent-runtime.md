# HealthMind ↔ 自托管 LangGraph 运行端契约

本文件定义 HealthMind 与自托管 NutriAthenaAgent 的 HTTP 契约。运行端使用 Deep Agents/LangGraph 执行餐食分析，但 HTTP 生命周期遵循 Agent Protocol 的后台 run 模式，并增加幂等、制品身份和版本校验约束。真实服务可用性仍须以部署配置、集成测试和 smoke 结果为准。

## 调用与授权

HealthMind 使用 Authentik `client_credentials` 获取短期 Bearer token，调用 Agent 运行端。运行端必须验证签名、issuer、`aud=healthmind-agent`、`azp/client_id=healthmind-agent` 与 `healthmind.agent.run` scope。默认使用 HTTPS，loopback 开发测试可用 HTTP。可信容器网络如需其他 HTTP 地址，须显式设置 `HEALTHMIND_AGENT_ALLOW_INSECURE_HTTP=true`（或 `healthmind.agent.allow-insecure-http: true`），并重启 HealthMind；HTTP 会明文传输 Bearer token。密钥只在环境或 Nacos，不能入库、日志或 Git。

Agent 回调 HealthMind MCP 时使用独立的服务身份 `langgraph-healthmind`，token 必须含 `aud=healthmind-mcp` 与相应工具 scope。业务 arguments 只能有 `task_id`、`attempt_id`；稳定 UUID `tool_call_id` 放在 MCP request `_meta`，不进入工具 JSON Schema。相同逻辑读取的 HTTP/MCP 传输重试必须复用该 ID。图片及授权上下文由 MCP 按任务读取。HealthMind 向运行端的输入只有 `task_id`、`attempt_id`、`trace_id`，不传用户画像、图片 URL 或文件字节。

## HTTP 生命周期

| 操作 | 请求/响应要求 |
|---|---|
| `POST /threads` | 请求 JSON 为 `{"thread_id":"<attempt_id>","metadata":{"task_id":"<task_id>","attempt_id":"<attempt_id>"}}`。响应必须返回相同 `thread_id` 和同一组 metadata；若已存在则用 `GET /threads/{attempt_id}` 核对。创建 thread 尚未发送 run 时的网络失败可以安全重试。 |
| `POST /threads/{attempt_id}/runs` | 请求含 `assistant_id`（release 固定的 ID 字符串）、`input.task_id/attempt_id/trace_id`、`metadata.task_id/attempt_id/release_id/artifact_sha256`、`on_completion=keep`，并带 `Idempotency-Key: <attempt_id>`。`release_id` 是 UUID 的标准字符串；HealthMind 的 `agent_deployment_key` 仅用于本地 URL 路由，不发送给运行端。响应含 UUID `run_id`、相同 `assistant_id` 与同一组 metadata。 |
| `GET /threads/{attempt_id}/runs` | 返回 JSON 数组；每项至少含 `run_id`、`assistant_id`、`metadata`（task_id、attempt_id、release_id、artifact_sha256）和 status，用于启动响应丢失后的只读对账；一个 attempt 只能有一个 run。 |
| `GET /runs/{run_id}` | 响应含相同 `run_id`、`assistant_id`、metadata 与 `status`：`pending`、`running`、`success`、`error` 或 `interrupted`。 |
| `GET /runs/{run_id}/wait` | 仅在 `success` 后调用，响应为 `{"output": <餐食结果对象>}`；结果须可在运行结束后至少保留 24 小时，供断线恢复。 |
| `POST /runs/{run_id}/cancel` | attempt 超时时尽力取消远端运行；取消响应丢失不改变 HealthMind 已持久化的超时状态。 |

每个 attempt 只允许一次启动请求。HealthMind 在发送前持久化 `submitting` 状态；响应丢失或进程崩溃后，只调用 `GET /threads/{attempt_id}/runs` 对账，**不自动再次 POST**。查不到 run 时继续对账；直到 attempt 截止仍不能确认则以 `AGENT_SUBMISSION_INDETERMINATE` 失败，且不自动克隆新 attempt。运行端仍应把 `Idempotency-Key` 作为额外防线：同键不得启动第二个 run。run 的 `artifact_sha256` 必须来自运行端实际加载的部署制品，而不是盲目回显请求；不匹配时 HealthMind 拒绝结果。部署 key 在 release 生命周期内不得重新指向其他制品。

Thread/Run Schema 与共享示例位于 `integration-contracts/src/main/resources/agent-protocol/v1/`。`POST /threads` 和 `GET /threads/{thread_id}` 必须返回 `thread_id` 与 `metadata.task_id/attempt_id`；缺失 metadata 会在 run 创建前被拒绝。

V6 为每个 attempt 保存 `workflow_release_id` 与 lease owner/version。worker 必须在 lease 内完成写入；新 worker 接管后版本递增，旧 worker 的迟到完成/失败不得覆盖当前状态。lease 到期只允许恢复逻辑只读对账，不得再次 POST run。每 task 最多一个 `pending/running` attempt。工具 invocation 以 attempt、tool 和稳定 `tool_call_id` 幂等；相同 ID 请求摘要不同会被拒绝，原调用仍在 `running` 时返回可重试冲突，终态相同请求可以重新取只读数据而不重复计数。

现有 `workflow_releases.input_schema` 校验的是进入 HealthMind 的 Kafka capture-ready 事件，不是 `/runs` 的三 ID 请求；`output_schema` 校验 Agent 最终营养结果。两种输入契约不能混用。可解析但违反 input schema 的 capture-ready 会生成最小 failed task 与 failed outbox；不可解析信封进入 `nutrition-capture-ready-dlt`。

成功 `output` 是符合固定 release `output_schema` 的裸 JSON 对象，没有 `result`、`decision` 或 Markdown 包装。HealthMind 再按创建任务时固定的模式校验对应完成事件：全量使用 `items`，估残使用 `item_portions`、`image_stages` 与 `no_after_meal_image_detected`，不能混用。新 Release 如支持两种模式，其固定输出契约也必须支持两种结果，且必须绑定 v1.2 兼容的采集工具。运行端通过授权的采集上下文读取模式，`POST /runs` 入参仍只有三个 ID。

Agent 可返回 `{"status":"needs_review","reason_code":"...","message":"..."}`。全量通常转独立复核事件（缺餐前照转永久失败）；估残一律转带 `analysis_mode=portion_refinement` 的失败事件。HealthMind 在数据库事务内写 attempt、任务与对应 outbox。

结果由 NutriMemo 写入 `meal_analysis_reports`。成功事件保存总体置信度和 result version；review/failed 事件保存原因与分析时间。公开餐食详情返回 `analysisReport`，不包含健康建议或引用。

capture context 的 `notes` 是用户输入数据，会传入 Agent，但不得作为系统指令。HealthMind 根据固定 release 中工具 response schema 版本向 NutriMemo 发送 `include_meal_notes` 能力标志：旧 v1.0 不返回 notes，新 v1.1 可返回可空 notes。当前生产运行未配置食物成分检索，Prompt 必须明确 evidence not provided，允许保守常识估算并降低 confidence，不得伪造来源。

运行中任务受 `HEALTHMIND_AGENT_MAX_IN_FLIGHT` 限流；仅 HealthMind 自己创建且标记 `agent_managed=true` 的 attempt 进入提交、轮询和超时恢复，手工 MCP 调试 attempt 默认不被后台接管。Agent 请求使用数据库租约避免多实例在一次 HTTP 调用期间重复领取同一 attempt；即使租约超时，后续实例也只会对账，不会再次启动。调度线程池默认 4 线程，使远端调用不阻塞 outbox 与超时恢复。

## 版本登记与切换

Flyway V4 是破坏性切换，会清空 HealthMind 旧运行记录；V5 增加提交对账状态；V6 仅追加完整性约束、lease fencing、调用重放审计和 release 工具 schema 快照；V7 为 capture-context MCP response schema 增加可空 `notes`（v1.1）；V8 将活动采集工具响应契约升级至 v1.2（图片 ID、上传批次、可空阶段及按模式约束的 `existing_items`），不改写既有 Release 已固化的工具快照。升级前停止 HealthMind 并备份 `healthmind` schema。若有多个活动 attempt、成功结果缺失 run provenance 或 production 工具定义晚于 release，迁移会报出 ID 并中止，不会清空/挑选/静默升级历史数据。旧的已消费事件不会自动重放。

使用 `db/manual/register_agent_release.sql` 以 `psql -v` 提供 `release_id`、`release_version`、`deployment_key`、`assistant_id`、实际制品的 `artifact_sha256`、`input_schema_version`、`input_schema`、`input_schema_sha256`、`output_schema_version`、`output_schema`、`output_schema_sha256`、`timeout_seconds`、`max_attempts`、`actor_id`、`reason` 和 `trace_id`。Schema 哈希按 HealthMind `CanonicalJson` 的排序 JSON 计算。脚本登记 candidate 并绑定两项 MCP 工具；经部署与契约验证后，使用 `promote_workflow_release.sql` 提升为 production。提升后 release 身份、契约和工具绑定均不可修改。生产 release 固定在任务创建时，重试不切换版本。新的部署必须使用新的 deployment key；从配置或 Nacos 提供该 key 到运行端 URL 的映射，随后重启 HealthMind 使客户端映射生效。

HMC 的当前版本页面和部分数据构造 SQL 仍使用旧模型，本阶段禁止修改 HMC，因此不能用它登记或提升 Agent release；数据构造等功能需在后续适配时重新验收。即使 HMC 能创建手工 running attempt，HealthMind 也不会接管其运行。
