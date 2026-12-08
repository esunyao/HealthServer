# HealthServer

本仓库包含 Gateway、Orion、NutriMemo、HealthMind、NutriAthenaAgent 和跨服务集成契约。AI 膳食分析由 HealthMind 的任务编排/MCP 授权与 NutriAthenaAgent 的持久化 Agent run 协作；运行时不再调用 Dify，原 Dify 膳食技能资产现维护在 NutriAthenaAgent/skills 中。`HealthMindControl` 的模型版本管理页面仍面向旧模型，尚不支持本轮接入的 Agent release（新运行端）；本轮不修改 HMC。跨服务 AI 链路的本地管理与手动调试入口见 [HealthMindControl](HealthMindControl/README.md)，运行端说明见 [NutriAthenaAgent](NutriAthenaAgent/README.md)。

阅读入口：根 [AGENTS.md](AGENTS.md)（规范、项目背景与阅读导航）→ 各模块 `AGENTS.md`（模块导航，如 [Orion](Orion/AGENTS.md)）→ 模块 `doc/README.md`（公开概览）。

餐食分量、原餐补图和餐后估残的跨服务流程见[餐食分析链路](HealthMindControl/doc/analysis-chain.md)。发布时按[运行端 Release 手册](NutriAthenaAgent/doc/release.md)核对部署制品和工具快照。
