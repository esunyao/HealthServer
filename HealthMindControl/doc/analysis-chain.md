# 餐食 AI 分析推送链路

本文说明餐食拍照分析从客户端提交到营养回写的完整跨服务链路。**当前生产架构已切换为自托管 `NutriAthenaAgent` 双模式链路**（支持整餐分析与餐后估残）；下半部分保留历史 Dify 链路说明，仅供核对旧记录与使用尚未适配新 Agent 的 `HealthMindControl` 实验台时参考。

---

## 一、当前自托管 Agent 双模式链路（生产方向）

系统将餐食 AI 分析拆为两条互不干扰的路径：**整餐分析（`full_analysis`）**负责看餐前照建立“一整道菜的基准营养”，**餐后估残（`portion_refinement`）**负责看餐后照优化“用户吃了多少比例”，绝不改动原餐菜品与整份基准。

### 1. 一图看懂两条路径的流转

```mermaid
sequenceDiagram
    actor U as 客户端 / 用户
    participant N as NutriMemo
    participant K as Kafka
    participant H as HealthMind
    participant A as NutriAthenaAgent
    participant O as Orion (经 MCP)

    U->>N: 首次提交 或 原餐补图后调用 reanalyze
    N->>N: 按餐食状态定模式：失败/待复核 → full_analysis；已完成 → portion_refinement
    N->>K: 通过 outbox 发布 nutrition.capture.ready.v1 (含 analysis_mode)
    K->>H: 消费事件，固定当前 production Release 与模式
    H->>A: POST /threads + POST /threads/{attempt_id}/runs (仅传 task/attempt/trace 三 ID)
    A->>H: 通过 HealthMind MCP 拉取 nutrimemo.capture_context.get (v1.2)
    H->>N: 内部查询已确认图片、批次与锁定菜品 (existing_items)
    opt full_analysis 需个体上下文
        A->>O: 经 MCP 拉取 orion.nutrition_context.get
    end
    A->>A: 视觉模型分析 + Python 确定性校验（识别图片阶段、计算估残比例）
    H->>A: GET /runs/{run_id}/wait 取回结构化裸 JSON
    H->>H: 双契约校验（Release output_schema + 目标事件 Schema）
    alt 全量分析成功
        H->>K: nutrition.analysis.completed.v1 (含整份基准与可选 image_stages)
        K->>N: 回写整份营养、个人摄入、照片阶段与汇总
    else 餐后估残成功
        H->>K: nutrition.portion_refinement.completed.v1 (仅含照片阶段与逐菜比例建议)
        K->>N: 单人未手调自动应用；多人或手调菜仅存建议；保留原整份基准
    else 缺餐前照 / 失败 / 全量待复核
        H->>K: nutrition.analysis.failed.v1 (含 analysis_mode) 或 review_required.v1
        K->>N: 全量失败更新主状态；估残失败仅结束独立估残状态，原报告保持可读
    end
```

### 2. 全量分析 vs 餐后估残速查表

| 核对维度 | 全量分析（`full_analysis`） | 餐后估残（`portion_refinement`） |
|---|---|---|
| **何时触发** | 新餐首次提交；或失败/待复核的原餐补传新图并调用 `reanalyze` | 已完成（`completed`）且存在正重量菜品的原餐补传新图并调用 `reanalyze` |
| **餐食状态字段** | 写入主状态 `analysis_status`（`queued → analysing → completed / failed / needs_review`） | 写入独立字段 `portion_refinement_status` 与 `portion_refinement_message`，**绝不降级主状态 `completed`** |
| **HealthMind 工具门禁** | 兼容旧 v1.0 / v1.1 与新 v1.2；未传模式时默认按全量处理 | 强制校验固定 Release 已绑定 **`nutrimemo.capture_context.get` v1.2** 快照，否则直接发带模式的失败事件 |
| **Agent 职责边界** | 从餐前照估算每道菜**整份克重与整份营养**；缺餐前照时强制拒收 `MISSING_BEFORE_MEAL_IMAGE` | 锁定已有 `item_id` 与整份克重，只识别每张图的阶段（`before_meal` / `after_meal` / `unclear`）并估算剩余克重 |
| **成功结果事件** | `nutrition.analysis.completed.v1` | 独立通道 `nutrition.portion_refinement.completed.v1`（物理 topic `nutrition-portion-refinement-completed`） |
| **NutriMemo 回写策略** | 写入主分析报告、整份基准、初始实吃比例、照片阶段与当日汇总 | **单人未手调菜**自动更新比例与汇总并将 `before_only` 升为 `before_after`；**多人餐或手调菜**保留原值仅存建议；未检出餐后照（`no_after_meal_image_detected=true`）优雅结束且保留原数据 |
| **异常与复核归口** | 缺餐前照发永久失败（不可同图重试，需补餐前照）；其余不确定结果走 `review_required` | 估残期间任何技术失败或复核请求均统一发 `nutrition.analysis.failed.v1`（`analysis_mode=portion_refinement`），不触发主餐食复核 |

### 3. 自托管 Agent 链路排障顺序

排查时先用 `meal_id` 与 `capture_session_id` 定位原餐与补图批次，再用当次请求的 `task_id` / `attempt_id` 按链路逐跳核对：

1. **客户端提交后状态未推进**：查 NutriMemo `nutri.integration_outbox` 是否生成记录与发布状态（区分全量与估残事件）。
2. **outbox 已发但 HealthMind 无任务**：查 Kafka topic `nutrition-capture-ready` 与 HealthMind 消费组 lag，或确认消息是否因契约非法进入 DLT。
3. **估残任务立刻失败且未调用 Agent**：优先检查目标任务固定的 `production` Release 是否绑定了 **`nutrimemo.capture_context.get` v1.2** 工具快照，以及输出契约是否包含双分支 `oneOf`。
4. **HealthMind 任务卡在 `queued` 或 `running`**：核对 `agent_deployment_key` 路由映射、Agent `/healthz` 连通性、以及 Agent `release_id` / `assistant_id` / `artifact_sha256` 是否与登记的 Release 完全一致。
5. **Agent 执行失败或退回 `MISSING_BEFORE_MEAL_IMAGE`**：查 `nutriathena_agent.agent_runs` 终态错误码及 MCP `ai_tool_invocations` 审计，确认图片白名单下载与视觉模型返回是否正常。
6. **HealthMind 已发结果但 NutriMemo 未更新**：核对全量消费组与独立估残消费组 `nutrition-portion-refinement-completed` 位点、`nutri.integration_inbox` 状态，以及是否命中“人工修正保护”或“多人餐/手调仅给建议”规则。

> [!TIP]
> **上线部署前必看**：部署前须依次确认 NutriMemo V5、HealthMind V8 及 `v1.2` 工具定义已到位，再按 [Release 手册](../../NutriAthenaAgent/doc/release.md)（或 [Navicat 手动登记教程](../../NutriAthenaAgent/doc/navicat-release.md)）计算制品摘要、人工登记 `candidate` 并晋升 `production`。接口契约详见 [NutriMemo OpenAPI](../../NutriMemo/openapi.yaml)、[事件契约](../../integration-contracts/doc/README.md) 与 [运行端 HTTP 契约](../../HealthMind/doc/agent-runtime.md)。

---

## 二、历史 Dify 链路与实验台（仅供旧记录与 HMC 调试参考）

> [!NOTE]
> 以下时序、持久化状态表与故障排查步骤描述的是**历史 Dify 工作流**。当前 `HealthMindControl`（HMC）的模型版本管理与部分调试功能尚未适配自托管 Agent release，仅供核对历史 Dify 记录或使用 HMC 实验台单步调试时参考。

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

### 各阶段持久化变化（历史 Dify 基线）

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

### 使用链路实验台（HMC）

实验台不是“一键跑完”。先创建 debug run，填入已知的 `user_id`、`meal_id`、`capture_session_id`、`event_id`、`task_id` 或 `trace_id`；之后每个边界分别点击预览和执行。

1. `Nutri outbox 暂停/放行` 控制真实 Nutri 发布器何时看见 capture-ready。
2. `直接投递 capture-ready` 用原 outbox payload 绕过发布器并添加 `x-hmc-debug-run` header；不会改业务消费组 offset。
3. `HealthMind task 暂停/放行` 只操作 `queued` 任务的调度时间，避免与真实 scheduler 抢占 running 任务。
4. `直接调用 Dify` 的 App API Key 只存在于当前内存请求，不写 SQLite、JSONL 或业务表。
5. `直接调用 MCP` 同理；可用 `initialize`、`tools/list`、`tools/call` 定位认证、schema 或工具错误。
6. `HealthMind result 暂停/放行` 控制结果 outbox 的重试时间，由真实发布器完成结果 Kafka 投递。
7. 右侧“实时证据”读取 task、attempt 和双端 outbox。调试运行与步骤结果保存在 `var/debug/control.sqlite3`，业务数据不自动删除。

所有阶段写入 `requester_service=HealthMindControl`（创建调试任务时）或 `x-hmc-debug-run`（直接 Kafka）作为来源标记。普通修复操作仍保留历史记录，不覆盖成功结果。

### 历史 Dify 故障定位顺序

先查数据库中最后一个已经发生的状态，再查下一个边界：

1. Nutri outbox 没有：提交事务未成功，问题在上传/confirm/submit。
2. outbox `published` 但 HM inbox 没有：查 Kafka topic、partition、HealthMind group lag。
3. HM inbox `processed` 但 task 没有：属于事务/约束异常，应查服务日志；正常实现二者同事务。
4. task `queued`：查 production release、App Key、调度时间。
5. attempt `running` 超时：查 Dify 网络与 workflow run；只能恢复最新 attempt。
6. Dify 报 MCP authentication：重新授权 Dify MCP 连接，确认 Authentik redirect URI、client/scope。
7. HM outbox `published` 但 Nutri inbox 没有：查结果 topic 与 Nutri group lag。
8. Nutri inbox `processed` 但餐食仍 analysing：查人工修订保护、meal/capture 状态一致性和回写事务日志。

---

## 相关文档

- [../AGENTS.md](../AGENTS.md) — 本模块（HealthMindControl）导航：页面、API、调试能力与安全边界。
- [../doc/README.md](./README.md) — 本模块公开文档入口。
- 链路两端：[../../NutriMemo/doc/README.md](../../NutriMemo/doc/README.md)（发布方/回写方）、[../../HealthMind/doc/README.md](../../HealthMind/doc/README.md)（编排方）、[../../NutriAthenaAgent/doc/README.md](../../NutriAthenaAgent/doc/README.md)（执行方）。
- [../../Orion/AGENTS.md](../../Orion/AGENTS.md) — MCP 取数的另一来源（最小营养健康上下文）。
- [../../integration-contracts/doc/README.md](../../integration-contracts/doc/README.md) — 跨服务事件契约（含物理 topic 与逻辑 `event_type` 区别）。
- [../../AGENTS.md](../../AGENTS.md) — 仓库规范、阅读导航与项目背景。
