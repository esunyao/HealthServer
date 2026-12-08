# integration-contracts — 模块大体说明

HealthServer 的跨服务契约单一来源（非可部署服务）。集中维护 Kafka 事件 JSON Schema、AsyncAPI、对应 Kotlin 数据类，以及 HealthMind 与 NutriAthenaAgent 共用的 Agent Protocol HTTP Schema 和示例夹具。

`NutriMemo`、`HealthMind` 与 `NutriAthenaAgent` 共享本模块；修改契约时须同步检查 Schema、AsyncAPI、数据类与所有生产/消费方。

---

## 契约文件清单

| 文件 | 内容 |
|---|---|
| `src/main/resources/schema/nutrition-capture-ready-v1.schema.json` | 采集就绪 / 触发分析事件（支持全量与估残模式） |
| `src/main/resources/schema/nutrition-analysis-completed-v1.schema.json` | 全量分析成功事件（含整份基准、可选估残与图片阶段） |
| `src/main/resources/schema/nutrition-portion-refinement-completed-v1.schema.json` | 餐后估残成功事件（独立通道，仅含图片阶段与锁定菜品比例，不含整份基准） |
| `src/main/resources/schema/nutrition-analysis-failed-v1.schema.json` | 分析失败事件（含缺餐前照拒收与带模式的估残失败） |
| `src/main/resources/schema/nutrition-analysis-review-required-v1.schema.json` | 需要人工复核事件（仅用于全量分析） |
| `src/main/resources/asyncapi/nutrition-analysis-v1.yaml` | AsyncAPI 3.0 收发通道描述 |
| `src/main/kotlin/cn/esuny/contracts/integration/v1/IntegrationEvents.kt` | Kotlin 事件类型与数据类 |
| `src/main/resources/agent-protocol/v1/` | Agent Thread/Run HTTP Schema 与共享示例 |

---

## Kafka 事件与命名边界

| 逻辑 `event_type` | 方向 | 说明 |
|---|---|---|
| `nutrition.capture.ready.v1` | NutriMemo → HealthMind | 触发全量分析或餐后估残 |
| `nutrition.analysis.completed.v1` | HealthMind → NutriMemo | 全量分析成功（建立整份基准） |
| `nutrition.portion_refinement.completed.v1` | HealthMind → NutriMemo | 餐后估残成功（独立物理 topic，不改整份基准） |
| `nutrition.analysis.failed.v1` | HealthMind → NutriMemo | 全量失败或估残失败 |
| `nutrition.analysis.review_required.v1` | HealthMind → NutriMemo | 全量分析需人工复核 |

### 容易混淆的三组基础规则
- **物理 topic vs 逻辑 `event_type`**：物理 topic 用短横线（如 `nutrition-capture-ready`），由部署配置指定；逻辑 `event_type` 用点号和版本号（如 `nutrition.capture.ready.v1`），二者不是同一字符串。
- **`schema_version` vs 文件名后缀 `v1`**：Schema `$id` 统一采用 `https://healthmind.local/schema/...`；信封 `schema_version` 固定为 `"1.0"`，文件名后缀 `v1` 表示事件契约主版本，不混用。
- **信封 `aggregate_id` vs outbox `aggregate_id`**：事件信封里的 `aggregate_id` 是 **meal ID**；NutriMemo 数据库 outbox 内部 `aggregate_id` 是 **capture session UUID**（同时作 Kafka key），排查时注意区分。跨语言序列化须保持 UUID、时间与大整数精度。

### 餐食分量与双模式关键字段速查

| 字段 / 错误码 | 出现事件 | 业务含义与兼容说明 |
|---|---|---|
| `analysis_mode` | `capture.ready`、`analysis.failed` | 可选，取值 `full_analysis` / `portion_refinement`；缺失时向后兼容视为 `full_analysis`。估残失败只结束独立估残状态，不影响主餐食。 |
| `portion_basis` | `analysis.completed` | 可选，`before_only`（仅餐前图）或 `before_after`（含餐后估残）；旧事件不含此字段仍有效。 |
| `leftover_weight_grams`、`estimated_consumed_ratio` | `analysis.completed`（菜品级） | 可选，分别表示餐后剩余克重与整桌消耗比例。**注意**：全量事件中的克重与营养均为**整份基准**，不是个人实吃量。 |
| `image_stages` | `analysis.completed`（可选）、`portion_refinement.completed`（必填） | AI 对每张已确认图片判定的阶段（`before_meal` / `after_meal` / `unclear`）。 |
| `item_portions`、`no_after_meal_image_detected` | `portion_refinement.completed` | 仅列出已知 `item_id` 的剩余克重、比例与置信度；未发现餐后图时 `no_after_meal_image_detected=true` 且不得附带任何比例更新。 |
| `MISSING_BEFORE_MEAL_IMAGE` | `analysis.failed` | 首次分析未检出餐前照片，属于不可同图重试的永久业务失败，需在原餐补传餐前照后重算。 |

---

## Agent Protocol

HealthMind 与 NutriAthenaAgent 的 Thread / Run 字段以 `agent-protocol/v1/` 为准。Thread 响应必须包含 `thread_id` 与 `metadata.task_id` / `attempt_id`，不可只在各自测试里手写孤立 mock。详见 [agent-protocol.md](./agent-protocol.md)。

---

## 验证与进一步阅读

```bash
./gradlew :integration-contracts:test
./gradlew :integration-contracts:build
cd NutriAthenaAgent && uv run --frozen python ../integration-contracts/src/test/python/test_portion_event_schema.py -v
uv run pytest -q
```

- [模块 AGENTS.md](../AGENTS.md) · [Agent Protocol](./agent-protocol.md)
- [餐食分析全链路](../../HealthMindControl/doc/analysis-chain.md) · [NutriMemo 概览](../../NutriMemo/doc/README.md) · [HealthMind 概览](../../HealthMind/doc/README.md) · [根 AGENTS.md](../../AGENTS.md)
