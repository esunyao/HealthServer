# HealthServer

HealthServer 是多应用共享的膳食与健康后端仓库。当前餐食 AI 分析采用 **HealthMind（任务编排与 MCP 授权）+ NutriAthenaAgent（持久化自托管运行端）** 协作架构，运行时已不再调用 Dify（原 Dify 膳食提示词与评测资产继续维护在 `NutriAthenaAgent/skills` 与 `AgentDeveloper` 中）。

> [!NOTE]
> `HealthMindControl`（本地运维台）的旧版本管理页面尚未适配新的 Agent Release，部署新版本请使用下文 Release 手册中的手动 SQL 流程，勿通过旧页面登记或晋升。

## 服务与模块速查

| 模块 | 职责一句话说明 | 公开概览 / 导航 |
|---|---|---|
| **Gateway** | API 网关（认证预处理、路由、限流与 `X-Gateway-Source` 注入） | [概览](gateway/doc/README.md) · [导航](gateway/AGENTS.md) |
| **Orion** | 用户画像、基础健康档案与头像存储 | [概览](Orion/doc/README.md) · [导航](Orion/AGENTS.md) |
| **NutriMemo** | 拍照膳食记录、整份基准与个人比例管理、原餐补图与营养汇总 | [概览](NutriMemo/doc/README.md) · [导航](NutriMemo/AGENTS.md) |
| **HealthMind** | 通用 AI 任务编排、Release 契约校验、Kafka 投递与 MCP 双层授权 | [概览](HealthMind/doc/README.md) · [导航](HealthMind/AGENTS.md) |
| **NutriAthenaAgent** | 自托管餐食分析运行端（支持整餐分析与餐后估残双模式） | [概览](NutriAthenaAgent/doc/README.md) · [架构](NutriAthenaAgent/doc/architecture.md) |
| **integration-contracts** | 跨服务 Kafka 事件 Schema、AsyncAPI、Kotlin 类型与 Agent Protocol 契约 | [概览](integration-contracts/doc/README.md) · [导航](integration-contracts/AGENTS.md) |
| **HealthMindControl** | 本机运维与旧链路排查台（仅监听 `127.0.0.1`） | [说明](HealthMindControl/README.md) · [导航](HealthMindControl/AGENTS.md) |

## 快速阅读与发布入口

- **项目规范与架构树根**：[根 AGENTS.md](AGENTS.md)（项目背景、边界与阅读导航）
- **餐食分量、原餐补图与餐后估残全链路**：[餐食分析链路与排障指南](HealthMindControl/doc/analysis-chain.md)
- **上线发布与 Release 人工登记**：[运行端 Release 手册](NutriAthenaAgent/doc/release.md) · [Navicat 手动登记教程](NutriAthenaAgent/doc/navicat-release.md)
