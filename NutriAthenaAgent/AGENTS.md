# NutriAthenaAgent — AI 工作指南（导航）

> 本文件只做导航与理解，不新增规范；规范来源是根 [`AGENTS.md`](../AGENTS.md) 与 [`doc/README.md`](./doc/README.md)。行为、接口、配置与安全结论以源码、契约与测试为准。

## 这个模块是什么

**餐食分析持久化 Agent 运行端**（默认端口 `8101`）：面向 HealthMind 暴露 Agent Protocol 兼容 HTTP 后台 run 接口，使用独立 PostgreSQL schema 管理幂等与租约执行，并通过只读 HealthMind MCP 与视觉模型完成单次餐食分析。

边界：
- owns：Agent HTTP run API、独立 `nutriathena_agent` PostgreSQL schema 与迁移、持久化 Worker、餐食视觉分析执行器、只读 HealthMind MCP 客户端、餐食技能资产（[`skills/`](./skills/README.md)）与两个轻量 LangGraph/LangChain 教学示例。
- not owns：业务数据、Kafka 事件、MCP 授权服务端与结果落库（归 `HealthMind` / `NutriMemo` / `Orion`）；跨服务契约单一来源（归 `integration-contracts`）。

## 快速事实

双模式路由见 `meal/runner.py`；锁菜估残与阶段校验见 `meal/refinement.py`，候选双模式契约见 `meal/release_schema.py`。

餐前整份、空估残回退与部分菜品估残见 `meal/runner.py` 和 `tests/meal/test_portion_estimation.py`，新候选输出契约见 [Release 指南](doc/release.md)。

| 项 | 值 |
|---|---|
| 类型 | 非 Gradle 模块；Python `>=3.11`，`uv` 管理（[`pyproject.toml`](./pyproject.toml)、`uv.lock`） |
| 入口 | [`main.py`](./src/nutriathena_agent/main.py)（脚本 `nutriathena-agent` / 兼容别名 `agentdevelop`） |
| 端口 | `NUTRIATHENA_HOST:NUTRIATHENA_PORT`（默认 `0.0.0.0:8101`） |
| 技术栈 | FastAPI + Uvicorn + LangChain 1.x `create_agent()` + `psycopg[binary,pool]` + MCP Python SDK + PyJWT + Loguru |
| 配置 | 纯函数解析（不改 `os.environ`）；优先级 `CLI 参数 > 环境变量 > .env > config.yaml > 默认值`；本地配置不提交 |
| 迁移 | [`migrations/0001_create_agent_runtime.sql`](./migrations/0001_create_agent_runtime.sql)；咨询锁 `nutriathena_agent.migrations`；显式 `migrate` 命令执行 |
| 共享 HTTP 夹具 | [`integration-contracts/src/main/resources/agent-protocol/v1/`](../integration-contracts/src/main/resources/agent-protocol/v1/) |
| 公开文档 | [`doc/README.md`](./doc/README.md)（运行契约）、[`doc/architecture.md`](./doc/architecture.md)（架构图与配置表）、[`doc/release.md`](./doc/release.md)、[`doc/navicat-release.md`](./doc/navicat-release.md) |

## 代码地图

| 包 / 文件 | 职责 |
|---|---|
| [`cli/`](./src/nutriathena_agent/cli/) | `parser.py`（命令树）、`commands.py`（表驱动分发与退出码）、`smoke.py`（`SmokeRunner` 安全冒烟对账） |
| [`api/`](./src/nutriathena_agent/api/) | `app.py`（挂载单一 `RuntimeManager` 与领域异常映射）、`dependencies.py`（JWT 认证与依赖）、`middleware.py`、`schemas.py`、`routes/{health,thread,run}.py` |
| [`runtime/`](./src/nutriathena_agent/runtime/) | `manager.py`（`RuntimeManager` 装配/生命周期/探活去重 + `migrate_database`）、`artifact.py`（制品摘要）、`paths.py`（资产根路径） |
| [`execution/`](./src/nutriathena_agent/execution/) | `ports.py`（结构协议）、`types.py`（`RuntimeIdentity`、规范化哈希、领域异常）、`service.py`（`RunService`）、`worker.py`（`DurableWorker` + `_LeaseHeartbeat`） |
| [`storage/`](./src/nutriathena_agent/storage/) | `pool.py`（`DatabasePool`）、`repository.py`（组合式 `PostgresRunRepository`）、`migrations.py`（校验和迁移） |
| [`integrations/`](./src/nutriathena_agent/integrations/) | `auth.py`（`TokenVerifier` + 共享 OAuth `fetch_client_credentials_token`）、`media.py`（白名单图片下载）、`model.py`（`ChatOpenAI` 工厂）、`mcp/{client,context,tools}.py`（`HealthMindMcpSession` 与 `AttemptContextToolset`） |
| [`meal/`](./src/nutriathena_agent/meal/) | `runner.py`（`LangChainMealRunner`）、`agent.py`（双工具 `create_agent`）、`prompt.py`（技能缓存组装）、`input.py`（不可执行数据构造与末消息提取）、`contract.py`（`MealAnalysis`/`NeedsReview` 严格校验） |
| [`config/`](./src/nutriathena_agent/config/) | `models.py`（不可变 Settings 值对象）、`loader.py`（`resolve_config_env` 与强类型加载器） |
| [`observability/`](./src/nutriathena_agent/observability/) | `logging.py`（`LoggingManager`）、`formatting.py`、`redaction.py`、`exceptions.py`、`levels.py`、`tracer.py`、`callback.py` |
| [`examples/`](./src/nutriathena_agent/examples/) | `basic_graph.py`（`langgraph.json` 指向的离线图）、`simple_agent.py`（最小工具 Agent） |

## 任务 → 读什么

| 你要做的事 | 先读 |
|---|---|
| 改 HTTP 端点 / 认证 / 错误映射 | [`api/app.py`](./src/nutriathena_agent/api/app.py) → [`api/dependencies.py`](./src/nutriathena_agent/api/dependencies.py) → `api/routes/` + [`doc/README.md`](./doc/README.md) |
| 改启动装配 / 生命周期 / 探活 | [`runtime/manager.py`](./src/nutriathena_agent/runtime/manager.py) → [`tests/runtime/test_lifecycle.py`](./tests/runtime/test_lifecycle.py) |
| 改 Run 幂等 / Worker 租约与取消 | [`execution/service.py`](./src/nutriathena_agent/execution/service.py) → [`execution/worker.py`](./src/nutriathena_agent/execution/worker.py) → [`storage/repository.py`](./src/nutriathena_agent/storage/repository.py) |
| 改数据库表结构或迁移 | [`storage/migrations.py`](./src/nutriathena_agent/storage/migrations.py) + [`migrations/`](./migrations/)（只增不改） |
| 改 MCP 读取 / 脱敏 / 图片下载 | [`integrations/mcp/`](./src/nutriathena_agent/integrations/mcp/) → [`integrations/media.py`](./src/nutriathena_agent/integrations/media.py) |
| 改餐食分析编排 / Prompt / 结果契约 | [`meal/runner.py`](./src/nutriathena_agent/meal/runner.py) → [`meal/contract.py`](./src/nutriathena_agent/meal/contract.py) → [`meal/prompt.py`](./src/nutriathena_agent/meal/prompt.py) |
| 改配置项或日志脱敏 | [`config/loader.py`](./src/nutriathena_agent/config/loader.py) / [`observability/logging.py`](./src/nutriathena_agent/observability/logging.py) + [`doc/architecture.md`](./doc/architecture.md) |
| 登记或升级 Release | [`doc/release.md`](./doc/release.md) / [`doc/navicat-release.md`](./doc/navicat-release.md) + [`runtime/artifact.py`](./src/nutriathena_agent/runtime/artifact.py) |

## 关键事实与易错点

- **线程与 Run 幂等**：一次 HealthMind attempt 固定一个 `thread_id == attempt_id` 且至多一个 run；`POST /threads` 与 `GET /threads/{thread_id}` 必须同时返回 `metadata.task_id` 与 `metadata.attempt_id`；同请求摘要重试返回原 run，不同摘要返回 `409 IDEMPOTENCY_CONFLICT`。
- **四项身份与 Fencing**：Worker 仅领取 `release_id`、`deployment_key`、`assistant_id`、`artifact_sha256` 全匹配的 pending run；执行前二次核对，异常错配以 `RUN_IDENTITY_MISMATCH` 终止；租约过期后标 `interrupted`，**永不重放模型调用**。
- **不可变基线**：`migrations/0001_create_agent_runtime.sql` 不可改写（已知历史 LF/CRLF 摘要互认）；`skills/` 正文、`build_system_prompt()` 摘要与 `MealAnalysis`/`NeedsReview` JSON Schema 摘要受 [`tests/contract/test_characterization.py`](./tests/contract/test_characterization.py) 锁定。
- **MCP 与图片安全**：`_meta.tool_call_id` 为 `uuid5(UUID(attempt_id), full_tool_code)`，不是业务参数；`capture_context` 预取一次并向模型返回脱敏缓存，`nutrition_context` 保留模型驱动时序；每工具每 attempt 最多调用一次。签名图片 URL 仅由 Worker 按 `NUTRIATHENA_MEDIA_ALLOWED_HOSTS` 白名单且禁重定向下载到内存，绝不进入模型上下文或常规日志。
- **无证据与注入防线**：`notes` 仅作为非可执行数据字段传入用户消息；当前生产无知识库检索，必须明确 `evidence_status="not_provided"`，允许保守常识估算并降置信度，不得伪造引用。
- **依赖边界**：`observability` 不得导入 `config`（受 `tests/observability/test_state.py` 回归保护）；`integrations/auth.py` 不得依赖 FastAPI；不读、不打印、不提交 `.env`、`config.yaml`、令牌、密钥或真实餐食内容。
- **制品摘要**：`artifact_sha256` 从实际加载代码、迁移、`skills/`、`pyproject.toml`、`uv.lock` 计算，受 `.gitattributes` 固定 LF 换行；任何源码/依赖改动都会改变摘要，升级前先对账旧任务并按 `doc/release.md` 登记新 release。

## 验证入口

在 `NutriAthenaAgent/` 执行：

```bash
uv sync --extra test
NUTRIATHENA_SKIP_LOCAL_CONFIG=1 uv run pytest -q -m "not integration"
NUTRIATHENA_SKIP_LOCAL_CONFIG=1 uv run nutriathena-agent graph
uv run pytest -q -m integration
```

测试目录说明见 [`tests/AGENTS.md`](./tests/AGENTS.md)。

## 相关文档

- [README.md](./README.md) — 安装、CLI 命令、Docker 部署与日志运维手册。
- [doc/README.md](./doc/README.md) — 模块大体说明与运行契约。
- [doc/architecture.md](./doc/architecture.md) — 架构图、状态机、时序图与全量配置表。
- [../HealthMind/doc/agent-runtime.md](../HealthMind/doc/agent-runtime.md) — HealthMind 侧对接契约。
- [../AGENTS.md](../AGENTS.md) — 仓库规范、阅读导航与项目背景。
