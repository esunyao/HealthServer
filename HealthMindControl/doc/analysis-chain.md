# 餐食 AI 分析推送链路

## 自托管 Agent 餐食分析

首次提交或在失败的原餐补传并确认照片后，NutriMemo 调度 `full_analysis`。已完成餐食补图后调度 `portion_refinement`，进度写入独立的 `portion_refinement_status`。上传批次表示先后顺序，图片的餐前、餐后或不明确阶段由分析结果给出。补图接口、数量上限与可重算条件见 [NutriMemo OpenAPI](../../NutriMemo/openapi.yaml)。

| 核对位置 | 全量分析 | 餐后估残 |
|---|---|---|
| HealthMind 接收 `nutrition.capture.ready.v1` | 缺省模式为 `full_analysis` | 检查固定 Release 的采集工具 v1.2 快照 |
| NutriAthenaAgent 通过 MCP 读取上下文 | 根据餐前照建立整份基准，缺餐前照报告 `MISSING_BEFORE_MEAL_IMAGE` | 对已有菜品 ID 和整份克重估残，返回图片阶段与逐菜建议 |
| HealthMind 发布成功事件 | `nutrition.analysis.completed.v1` | `nutrition.portion_refinement.completed.v1` |
| NutriMemo 回写 | 保存主分析报告、菜品、摄入及营养汇总 | 单人未手调菜可自动应用。多人餐或已手调菜保留个人比例，等待显式采纳 |

估残遇到技术失败时，失败事件携带 `analysis_mode=portion_refinement`。未检出餐后照时，Agent 返回 `no_after_meal_image_detected`。两种情况都可从原餐查看延伸提示、原报告与摄入。核查时先用 `meal_id` 和 `capture_session_id` 找到原餐，再按当前请求的 `task_id`、`attempt_id` 对照 MCP 调用、结果事件和 NutriMemo 回写。字段以[事件契约](../../integration-contracts/doc/README.md)、[回写说明](../../NutriMemo/doc/README.md)及[运行端 HTTP 契约](../../HealthMind/doc/agent-runtime.md)为准。

部署人员先验证 NutriMemo V5、HealthMind V8 及 v1.2 工具定义，再按实际制品生成摘要、登记 candidate、核对其工具绑定和在途任务。登记与晋升步骤见 [Release 手册](../../NutriAthenaAgent/doc/release.md)。

## 历史 Dify 链路与实验台

以下时序、状态表及排障步骤描述旧 Dify 工作流，供核对历史记录及使用 HealthMindControl 实验台时参考。

```mermaid
sequenceDiagram
    actor U as Android / 用户
    participant N as NutriMemo
    participant NDB as PostgreSQL nutri
    participant K as Kafka
    participant H as HealthMind
    participant HDB as PostgreSQL healthmind
    participant D as Dify Workflow
    participant M as HealthMind MCP
    participant O as Orion

    U->>N: 创建 capture session、预签名、上传、confirm、submit
    N->>NDB: 同一事务写 meal_records(queued)、session(ready_for_analysis)、outbox(pending)
    NDB-->>N: commit
    N->>NDB: claim outbox → publishing
    N->>K: nutrition.capture.ready.v1
    K-->>N: delivery report
    N->>NDB: outbox=published；meal/session=analysing
    K->>H: nutrition-capture-ready
    H->>HDB: 同一事务写 inbox(processing)、ai_tasks(queued)，再 inbox=processed
    H->>HDB: scheduler claim task(running)，创建 attempt(running)
    H->>D: POST /v1/workflows/run
    D->>M: initialize / tools/list / tools/call
    M->>HDB: 校验 running task、attempt、release/tool/scope；记录 invocation
    M->>N: 读取已确认图片与餐食采集上下文
    M->>O: 读取最小营养健康上下文
    D-->>H: workflow succeeded / failed
    H->>HDB: attempt + task + result；写 result outbox(pending)
    H->>K: nutrition.analysis.completed.v1 或 failed.v1
    H->>HDB: outbox=published
    K->>N: completed / failed
    N->>NDB: inbox；锁 meal；替换 AI 营养结果；更新 meal/session；inbox=processed
```

## 各阶段持久化变化

| 阶段 | PostgreSQL 变化 | Kafka 变化 | 可观察的正常状态 |
|---|---|---|---|
| 图片提交 | `nutri.meal_capture_sessions` 进入 `ready_for_analysis`；`meal_records.analysis_status=queued`；新增 `nutri.integration_outbox(pending)` | 无 | 三项在一次事务中出现 |
| Nutri 发布 | outbox `pending → publishing → published`；成功后 session/meal 进入 `analysing` | `nutrition-capture-ready` offset 增加 | 发布失败为 `failed` 并设置重试时间 |
| HM 消费 | 新增 `healthmind.integration_inbox`；校验后新增 `ai_tasks(queued)`；inbox 变 `processed` | HealthMind 消费组 offset 前进 | 同一 event_id 最多一个 inbox/task |
| 调度执行 | task `queued → running`；新增 `ai_task_attempts(running)` | 无 | attempt_no 递增，deadline/timeout 可计算 |
| MCP 工具 | 新增/更新 `ai_tool_invocations`；只返回最小上下文 | 无 | task、attempt、release、scope 均匹配 |
| Dify 成功 | attempt/task `succeeded`；新增 `ai_task_results` 与 HM outbox `pending` | 尚无 | result hash 与输出 schema 对应 |
| Dify 失败 | attempt `failed/timed_out`；可重试则 task 回 `queued`；耗尽则 task `failed` + failure outbox | 尚无 | failure_code/category 可定位 |
| HM 发布结果 | HM outbox `pending → publishing → published` | completed 或 failed topic offset 增加 | delivery report 可定位 partition/offset |
| Nutri 回写 | 新增 Nutri inbox；锁定 meal 后写 items/nutrients/summary，meal/session `completed` 或 `failed` | Nutri 消费组 offset 前进 | inbox `processed`，客户端列表不再“等待 AI” |

## 使用链路实验台

实验台不是“一键跑完”。先创建 debug run，填入已知的 `user_id`、`meal_id`、`capture_session_id`、`event_id`、`task_id` 或 `trace_id`；之后每个边界分别点击预览和执行。

1. `Nutri outbox 暂停/放行` 控制真实 Nutri 发布器何时看见 capture-ready。
2. `直接投递 capture-ready` 用原 outbox payload 绕过发布器并添加 `x-hmc-debug-run` header；不会改业务消费组 offset。
3. `HealthMind task 暂停/放行` 只操作 `queued` 任务的调度时间，避免与真实 scheduler 抢占 running 任务。
4. `直接调用 Dify` 的 App API Key 只存在于当前内存请求，不写 SQLite、JSONL 或业务表。
5. `直接调用 MCP` 同理；可用 `initialize`、`tools/list`、`tools/call` 定位认证、schema 或工具错误。
6. `HealthMind result 暂停/放行` 控制结果 outbox 的重试时间，由真实发布器完成结果 Kafka 投递。
7. 右侧“实时证据”读取 task、attempt 和双端 outbox。调试运行与步骤结果保存在 `var/debug/control.sqlite3`，业务数据不自动删除。

所有阶段写入 `requester_service=HealthMindControl`（创建调试任务时）或 `x-hmc-debug-run`（直接 Kafka）作为来源标记。普通修复操作仍保留历史记录，不覆盖成功结果。

## 故障定位顺序

先查数据库中最后一个已经发生的状态，再查下一个边界：

1. Nutri outbox 没有：提交事务未成功，问题在上传/confirm/submit。
2. outbox `published` 但 HM inbox 没有：查 Kafka topic、partition、HealthMind group lag。
3. HM inbox `processed` 但 task 没有：属于事务/约束异常，应查服务日志；正常实现二者同事务。
4. task `queued`：查 production release、App Key、调度时间。
5. attempt `running` 超时：查 Dify 网络与 workflow run；只能恢复最新 attempt。
6. Dify 报 MCP authentication：重新授权 Dify MCP 连接，确认 Authentik redirect URI、client/scope。
7. HM outbox `published` 但 Nutri inbox 没有：查结果 topic 与 Nutri group lag。
8. Nutri inbox `processed` 但餐食仍 analysing：查人工修订保护、meal/capture 状态一致性和回写事务日志。

## 相关文档

- [../AGENTS.md](../AGENTS.md) — 本模块（HealthMindControl）导航：页面、API、调试能力与安全边界。
- [../doc/README.md](./README.md) — 本模块公开文档入口。
- 链路两端：[../../NutriMemo/AGENTS.md](../../NutriMemo/AGENTS.md)（发布方/回写方）、[../../HealthMind/AGENTS.md](../../HealthMind/AGENTS.md)（消费方/执行方）。
- [../../Orion/AGENTS.md](../../Orion/AGENTS.md) — MCP 取数的另一来源（最小营养健康上下文）。
- [../../integration-contracts/AGENTS.md](../../integration-contracts/AGENTS.md) — 本链路事件的字段契约（含物理 topic 与 event_type 的区别）。
- [../../AGENTS.md](../../AGENTS.md) — 仓库规范、阅读导航与项目背景。
