# NutriMemo — 模块大体说明

HealthServer 的拍照膳食记录服务（默认端口 `8099`）。客户端创建采集会话、上传并确认图片后显式提交识别；AI 分析通过 Kafka 异步交给 HealthMind。

## 技术栈

| 组件 | 说明 |
|---|---|
| Web | Spring WebMVC（Servlet） |
| 数据库 | PostgreSQL，`nutri` schema；V3 保存分析报告，V4 区分整份基准和实际摄入，V5 保存补图批次、图片阶段与独立延伸状态 |
| 消息 | Kafka，outbox 发布与结果事件消费 |
| 对象存储 | S3 兼容协议，客户端通过 presigned URL 直传 |
| 契约 | `NutriMemo/openapi.yaml` v2.0.0 |

数据库、Kafka、Authentik 和对象存储地址只从环境变量或 Nacos 注入。

用户侧请求只信任 Gateway 注入的 `X-Gateway-Source: HealthServer-Gateway` 与 `X-Auth-Subject` 头；服务本身不校验用户令牌，绕过 Gateway 直连即绕过认证。

## 主流程

```text
创建采集会话 → 申请上传地址 → 上传并确认图片 → 提交餐食
  → 事务写入餐食与 capture-ready outbox → 发布 Kafka
  → HealthMind 执行分析 → 发布 completed / failed / review-required 结果
  → NutriMemo 消费结果并写回餐食营养数据
```

outbox 负责可靠发布；Kafka 是服务间事件通道。分析结果消费使用 `enable-auto-commit=false`，Spring listener 的确认模式是 `record`。

V4 将历史营养值回填为整份基准、历史比例设为 100%，并保留原摄入汇总。迁移要求
所有营养写入路径提供整份基准，须与对应版本的 NutriMemo 成套上线，不单独部署。

V5 为图片记录上传批次（已有图片为第 1 批）和可空的 AI 餐前/餐后/不明确标注，每餐仍最多 10 张。
餐食另存分量延伸分析状态（默认 `idle`）与可空提示；延伸分析排队、进行或失败均不改变原餐食的
`analysis_status`。在 `/v1/nutri/meals/{mealId}` 下先调用 `images/presign` 和
`images/{imageId}/confirm`，再调用 `reanalyze`。同一批至少确认一张新图才可提交。
失败或待复核的餐次用所有已确认图片全量重算；已完成的餐次须有正重量菜品，仅排队分量延伸，
原报告保持可读。详情返回已确认图片、批次、AI 阶段、独立延伸状态与提示。

## 接口范围

采集提交支持 `dinersCount`（1–50，默认 1）。修正餐次 `PUT` 的 `nutrients` 是整份营养；
结果消费者将可选分量字段的显式 `null` 按缺省处理；整份及实际摄入分别保存，实际克重保留三位、营养保留六位小数，均四舍五入。
详情将 `baseNutrients` 和实际摄入 `nutrients` 分别返回。`PATCH /v1/nutri/meals/{mealId}/portions`
在同一事务内按菜品调整 0–300% 的食用比例，并刷新餐次和当日汇总。调整不改变整份基准。
AI 回写时一人餐可用餐后估残，多人餐仅按人数均分，整桌估残只作为参考。晚到的 AI 结果
不会替换人工修正的菜品，也不会重新添加用户已全部清空的菜品。

- `/v1/nutri/capture-policy`：读取采集限制。
- `/v1/nutri/capture-sessions/**`：创建、查询、取消、上传确认、提交和重试采集会话（提交与重试返回 202，表示已进入异步分析）。
- `/v1/nutri/meals/**`：查询、修改和删除餐次。
- `/v1/nutri/summaries/**`：读取单日汇总和趋势。
- `/internal/v1/analysis-context/capture`：供 HealthMind 读取已确认图片与餐次上下文，不经 Gateway。

## 代码位置

- `controller/`：对外餐食和采集接口。
- `internal/CaptureAnalysisContext`：内部分析上下文端点及其安全边界。
- `integration/`：outbox 发布、分析结果消费和集成策略。
- `persistence/`、`service/`、`model/`：数据库访问、业务服务和数据模型。

## 验证

```bash
./gradlew :nutrimemo:test
./gradlew :nutrimemo:bootRun
```

`bootRun` 需要 PostgreSQL、Kafka、Nacos、Authentik 和 S3 兼容对象存储的环境配置。

设置 `NUTRIMEMO_TEST_JDBC_URL`（以及需要时的 `NUTRIMEMO_TEST_JDBC_USER`、
`NUTRIMEMO_TEST_JDBC_PASSWORD`）可执行真实 PostgreSQL 迁移回归。必须使用没有
`nutri` schema 的一次性测试库，不要指向业务库。

`GET /v1/nutri/meals/{mealId}` 是结构化营养报告入口。响应包含菜品、份量、营养素、
`analysisStatus` 和 `analysisReport`；报告保存总体置信度、结果版本、复核/失败原因及分析时间，
不生成健康建议或来源引用。

全量分析区分 completed、failed、review-required 三种结果。`needs_review` 与一般的 `failed` 允许显式
retry；缺少餐前照时不能重试同一组图片，需在原餐次补充并确认餐前照后调用 `reanalyze`。无法解析的结果信封进入
`nutrition-analysis-result-dlt`；可定位到当前全量分析的非法结果记录失败原因。
不可恢复事件立即进入 DLT；数据库等普通异常先按 Spring Kafka 错误处理器有限重试。

延伸成功单独消费 `nutrition-portion-refinement-completed`；延伸失败沿用失败事件并携带
`analysis_mode=portion_refinement`。结果须匹配当前请求、餐次及图片/菜品归属。服务端从整份克重
和剩余克重重算建议，仅对未手调的一人餐自动更新实际摄入和汇总；多人餐或手调菜只更新建议。
本轮实际应用了估残比例时，整餐分量依据从 `before_only` 更新为 `before_after`；仅给建议时不变，`manual` 始终保留。
没有餐后照或本轮失败时保留原报告、整份基准和实际摄入，仅结束本轮延伸任务。

capture-context 的 `notes` 只为新工具 Schema 返回。HealthMind 固定 release 发送
`include_meal_notes=true` 时才包含非空备注；旧 v1.0 release 保持原响应形状，避免破坏已冻结的
`additionalProperties:false` 契约。
v1.2 工具另传 `analysis_mode` 才会返回图片 ID、上传批次与显式可空的阶段；全量分析返回
空 `existing_items`，分量延伸仅返回可估算的已有菜品 ID、名称和正的整份克重。

## 进一步阅读

- [模块 AGENTS.md](../AGENTS.md)：AI 导航（任务 → 读什么、状态机与易错点）。
- [根 AGENTS.md](../../AGENTS.md)：仓库规范、阅读导航与项目背景。
- [integration-contracts/doc/README.md](../../integration-contracts/doc/README.md)：跨服务事件契约。
