# NutriMemo — 模块大体说明

HealthServer 的拍照膳食记录与营养统计服务（默认端口 `8099`）。负责餐食采集会话、图片预签名上传确认、原餐补图、餐食报告与营养汇总管理；AI 视觉分析通过 Kafka 异步交给 HealthMind。

---

## 技术栈与安全边界

| 组件 | 说明 |
|---|---|
| Web | Spring WebMVC（Servlet） |
| 数据库 | PostgreSQL，`nutri` schema（Flyway 管理，当前至 V5） |
| 消息 | Kafka，outbox 可靠发布 + 手动 `record` 确认消费（`enable-auto-commit=false`） |
| 对象存储 | S3 兼容协议，客户端经 presigned URL 直传 |
| 接口契约 | `NutriMemo/openapi.yaml` v2.0.0 |

- 数据库、Kafka、Authentik 与对象存储配置全部经环境变量或 Nacos 注入。
- 用户侧接口**只信任 Gateway 注入的 `X-Gateway-Source: HealthServer-Gateway` 与 `X-Auth-Subject` 请求头**，服务自身不验用户 JWT，切勿绕过 Gateway 暴露直连。

---

## 核心业务规则速览

| 规则主题 | 通俗说明 |
|---|---|
| **整份基准与实际摄入分离** | 每道菜永久分别保存**整份营养（`baseNutrients`）与整份克重**，以及**个人实际摄入（`nutrients`）与实吃克重**（克重保留 3 位、营养保留 6 位小数，四舍五入）。修正餐次 `PUT` 传入的是整份营养。 |
| **个人比例与共餐人数** | 提交支持可选 `dinersCount`（`1–50`，默认 `1`）；调整接口 `PATCH /v1/nutri/meals/{mealId}/portions` 在同一事务内支持每道菜 `0%–300%` 比例调整并刷新餐次与当日汇总，**绝不修改整份基准**。 |
| **原餐补图与模式分流** | 每餐累计上限 **10 张**已确认图片。在 `/v1/nutri/meals/{mealId}` 下先完成至少一张新图的 `images/presign` → `confirm`，再调用 `reanalyze` 触发分析：失败/待复核的餐走**全量重算**；已完成且有正重量菜品的餐走**独立餐后估残**，原报告始终可读。 |
| **餐后估残回写与保护** | 估残结果须匹配当前请求、餐次与图片/菜品归属。服务端根据整份克重与剩余克重重算比例：**单人餐未手调菜**自动更新实际摄入并将 `portion_basis` 从 `before_only` 升为 `before_after`（`manual` 始终保留）；**多人餐或手调菜**只保存 AI 建议，不覆盖个人比例。 |
| **缺餐前照与人工修正保护** | 缺少餐前照的失败不允许直接同图 retry，需在原餐补传并确认餐前照后调用 `reanalyze`。晚到的 AI 结果绝不覆盖人工修正过的菜品，也不会恢复用户已清空的菜品；无餐后照或估残失败时只结束本轮估残，原餐保持 `completed`。 |

---

## 主流程：首次提交与原餐补图

```text
首次提交：创建采集会话 → 申请上传地址 → 直传并确认图片 → 提交餐食 (202)
          → 事务写餐食 + outbox → 发布 Kafka (full_analysis)
          → 消费 completed / failed / review-required 并回写

原餐补图：对已有 mealId 申请预签名 → 直传并确认 ≥1 张新图 → 调用 reanalyze (202)
          ├─ 原餐为 failed / needs_review → 发布 full_analysis（用全部已确认图重算）
          └─ 原餐为 completed（有正重量菜）→ 发布 portion_refinement（写独立估残状态）
             → 消费 nutrition-portion-refinement-completed（或带模式的 failed）回写比例/建议
```

- 无法解析的 Kafka 结果信封进入 `nutrition-analysis-result-dlt`；不可恢复事件直接进 DLT，数据库等瞬态异常按 Spring Kafka 错误处理器有限重试。

---

## 接口范围

- `/v1/nutri/capture-policy`：读取客户端采集策略（张数、单图体积、允许格式等）。
- `/v1/nutri/capture-sessions/**`：创建、查询、取消、上传确认、提交（`202`）与失败重试（`202`）。
- `/v1/nutri/meals/**`：分页查询、结构化详情与报告（`analysisReport`，不含健康建议或来源引用）、元数据/整份修正、分量批量调整（`PATCH .../portions`）、原餐补图（`images/presign`、`images/{imageId}/confirm`、`reanalyze`）及删除。
- `/v1/nutri/summaries/**`：单日营养汇总与多日趋势。
- `/internal/v1/analysis-context/capture`：供 HealthMind 内部拉取已确认图片与餐次上下文，**不经 Gateway 暴露**。

---

## 数据迁移与上下文版本兼容

- **Flyway 演进**：
  - **V3**：保存结构化分析报告（总体置信度、版本、原因码与分析时间）。
  - **V4**：拆分整份基准与实际摄入，历史记录回填为 100% 基准并保留原汇总；须与对应版本 NutriMemo 成套上线，不单独部署。
  - **V5**：记录图片上传批次（`upload_round`，历史图片为第 1 批）、可空 AI 图片阶段（`ai_detected_stage`），以及餐食独立估残状态（`portion_refinement_status`，默认 `idle`）与提示消息。
- **内部 `capture-context` 兼容**：
  - 旧 `v1.0` Release 维持原响应形状，防止破坏已冻结的 `additionalProperties: false` 契约；
  - 仅当 HealthMind 传入 `include_meal_notes=true`（v1.1+）才返回非空用户备注；
  - 仅当传入 `analysis_mode`（v1.2+）才返回图片 ID、上传批次与显式可空的 `ai_detected_stage`，并在 `portion_refinement` 模式下附带锁定菜品（`existing_items`：ID、名称与正整份克重；全量分析为空数组）。

---

## 代码位置与验证

- `controller/`：对外餐食、补图与采集接口。
- `internal/CaptureAnalysisContext`：内部分析上下文端点及其安全边界。
- `integration/`：outbox 发布、全量与估残结果消费与回写策略。
- `persistence/`、`service/`、`model/`：数据库访问、业务服务与数据模型。

```bash
./gradlew :nutrimemo:test
./gradlew :nutrimemo:bootRun
```

- `bootRun` 需要 PostgreSQL、Kafka、Nacos、Authentik 与 S3 兼容对象存储环境配置。
- 设置 `NUTRIMEMO_TEST_JDBC_URL`（及按需配置用户名/口令）可运行真实 PostgreSQL 迁移回归；**必须指向不含 `nutri` schema 的一次性空库，严禁指向业务库**。

## 进一步阅读

- [模块 AGENTS.md](../AGENTS.md)：AI 导航（任务 → 读什么、状态机与易错点）。
- [餐食分析全链路](../../HealthMindControl/doc/analysis-chain.md)：双模式跨服务时序与排障顺序。
- [跨服务事件契约](../../integration-contracts/doc/README.md) · [根 AGENTS.md](../../AGENTS.md)。
