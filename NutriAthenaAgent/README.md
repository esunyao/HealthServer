# NutriAthenaAgent

[AI 导航](AGENTS.md) · [模块说明与运行契约](doc/README.md) · [架构与配置参考](doc/architecture.md) · [Release 登记指南](doc/release.md)

NutriAthenaAgent 是 HealthMind 的餐食分析持久化运行服务。它向 HealthMind 暴露 Agent Protocol 兼容的 HTTP 后台 run 接口，通过独立 PostgreSQL schema (`nutriathena_agent`) 提供幂等提交、租约/fencing 执行、取消与留存控制，并经由只读 HealthMind MCP 与视觉语言模型完成单次餐食分析。本模块同时保留两个轻量的 LangGraph / LangChain 教学示例。

## 快速开始

使用 Python 3.11+ 与 `uv` 安装依赖：

```bash
cd NutriAthenaAgent
uv sync --extra test
```

在 `NutriAthenaAgent/` 下创建本地 `config.yaml`（或 `.env`），填入实际地址与凭据。`config.yaml`、`.env` 及其样例文件均不纳入 Git 跟踪。

```yaml
database:
  url: ""                     # PostgreSQL DSN
release_id: ""                # HealthMind 已登记 release 的 UUID
deployment_key: meal-analysis-v1
assistant_id: nutriathena-meal-agent
oauth:
  issuer: https://issuer.example.invalid/application/o/healthmind/
  jwks_url: https://issuer.example.invalid/application/o/healthmind/jwks/
model:
  base_url: https://model.example.invalid/v1
  api_key: ""
meal:
  model_id: ""                # 支持图片输入的视觉模型
mcp:
  url: https://healthmind.example.invalid/mcp
  oauth_token_url: https://issuer.example.invalid/application/o/token/
  client_id: ""
  client_secret: ""
media:
  allowed_hosts: [media.example.invalid]
```

**配置优先级**：CLI 显式参数（如 `--debug`） > Shell/容器环境变量 > `.env` > `config.yaml` > 代码默认值。

- 嵌套 YAML 键按路径映射为 `NUTRIATHENA_*` 环境变量（如 `model.api_key` → `NUTRIATHENA_MODEL_API_KEY`），列表映射为逗号分隔值；文件中的空字符串与 `null` 不覆盖低优先级配置。
- `.env` 仅解析 `NUTRIATHENA_*` 的逐行 `KEY=VALUE`（支持成对引号，不展开 `${VAR}` 或 `export`）。配置加载采用纯解析，不修改进程全局 `os.environ`。
- 完整配置键映射、校验边界与默认值见 [架构与配置参考](doc/architecture.md#配置参考)。

执行显式 SQL 迁移后启动 HTTP 服务与持久化 Worker（默认监听 `0.0.0.0:8101`）：

```bash
uv run nutriathena-agent migrate
uv run nutriathena-agent serve
```

## CLI 命令速查

可通过 `uv run nutriathena-agent`、`uv run agentdevelop`（兼容别名）或 `python -m nutriathena_agent.main` 调用：

| 命令 | 用途 | 关键参数 |
|---|---|---|
| `graph [text]` | 运行离线 LangGraph 教学示例（无子命令时默认执行） | 可选文本 |
| `agent [question]` | 运行最小 LangChain Agent 教学示例（需配置 `model.*`） | 可选问题 |
| `migrate` | 在咨询锁下应用并校验 PostgreSQL 版本化 SQL 迁移 | 无 |
| `serve` | 启动 HTTP 服务与持久化 Worker（不自动执行迁移） | `--debug [off\|trace\|full]` |
| `meal` | 直接运行一次已授权 attempt（绕过持久化队列，仅限排查/本地调试） | `--task-id`、`--attempt-id`、`--trace-id`、`--debug` |
| `smoke` | 通过 OAuth 对已部署 HTTP 服务执行一次安全冒烟测试 | `--task-id`、`--attempt-id`、`--trace-id` |

**退出码**：`0` 成功；`2` 配置缺失、执行失败或任务终态非正常分析；`3` `smoke` 轮询超时且远端仍未结束。

## Docker / Dockge 部署

本目录包含自包含的 [Dockerfile](Dockerfile)（Python 3.11 Alpine + `uv.lock` 哈希校验）与 [docker-compose.yaml](docker-compose.yaml)。

- Compose 默认从 GitHub `master` 分支的 `NutriAthenaAgent/` 子目录构建（可通过 `NUTRIATHENA_GIT_REF` 覆盖）；本地未推送改动不会进入镜像。
- 在部署目录配置 `.env`（含 `HEALTHSERVER_DOCKER_NETWORK` 与各 `NUTRIATHENA_*` 变量），或按 Compose 注释只读挂载本地 `config.yaml`。含 `$` 的密钥请使用单引号包裹或按 Compose 规则转义。
- 容器启动时先执行 `migrate` 再 `exec serve`；迁移失败则容器直接退出，不会带病提供服务。

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f nutriathena-agent
```

代码、迁移、依赖锁或 `skills/` 变更都会改变 `artifact_sha256`。升级前请先对账旧 release 的 pending/running 任务；构建完成后在目标镜像内计算实际摘要，并按 [Release 登记指南](doc/release.md)（或 [Navicat 教程](doc/navicat-release.md)）登记并提升新 release：

```bash
docker run --rm --network none --entrypoint python nutriathena-agent:local \
  -c "from nutriathena_agent.runtime.artifact import compute_artifact_sha256; print(compute_artifact_sha256())"
```

> HealthMind 默认只允许 HTTPS 或 loopback HTTP 访问 Agent；容器内网使用非 loopback HTTP 时，须在 HealthMind 显式启用 `HEALTHMIND_AGENT_ALLOW_INSECURE_HTTP=true`。

## 日志与调试模式

日志由 `LoggingManager` 经 Loguru 统一渲染输出至 `stderr`；配置 `NUTRIATHENA_LOG_FILE` 时额外写入轮转文件（10 MB 轮转、保留 7 天，始终无 ANSI 转义）。文本模式采用类 NoneBot2 风格的 `MM-DD HH:mm:ss [LEVEL] subsystem | event - message k=v  [trace=...]`（如 `11-29 15:40:16 [SUCCESS] runtime | service.started host=0.0.0.0 port=8101 worker=true`），关键成功节点启用绿色 `[SUCCESS]` 级别；`NUTRIATHENA_LOG_FORMAT=json` 输出单行扁平 JSON；`NUTRIATHENA_LOG_COLOR=auto` 自动识别 TTY / JetBrains 控制台并尊重 `NO_COLOR` / `FORCE_COLOR`。

| 调试级别 | 输出范围 |
|---|---|
| `off`（默认） | `INFO` 运行日记：HTTP、Worker、Meal 阶段耗时、终态、ID 及脱敏异常链 |
| `trace` | 额外启用 `DEBUG` 步骤事件：MCP OAuth/连接、LangGraph 节点、模型与工具调用、Token 统计、租约心跳 |
| `full` | 在 `trace` 基础上输出餐食备注、模型输入输出与工具结果（仍会脱敏凭据与 URL）；**仅限本地开发** |

```bash
NUTRIATHENA_DEBUG=trace uv run nutriathena-agent serve
uv run nutriathena-agent meal --debug --task-id <uuid> --attempt-id <uuid>
NUTRIATHENA_LOG_FORMAT=json NUTRIATHENA_LOG_FILE=logs/agent.log uv run nutriathena-agent serve
```

## 验证与冒烟测试

离线测试全部使用合成数据与模拟传输，不连接任何外部服务；集成测试会创建并回收独立的临时 PostgreSQL 17 Docker 容器：

```bash
NUTRIATHENA_SKIP_LOCAL_CONFIG=1 uv run pytest -q -m "not integration"
NUTRIATHENA_SKIP_LOCAL_CONFIG=1 uv run nutriathena-agent graph
uv run pytest -q -m integration
```

真实环境 `smoke` 须使用已获授权的 task/attempt 及 `smoke.*` OAuth 配置；提交结果不确定时自动经 `GET /threads/{attempt_id}/runs` 只读对账，输出仅含 ID、状态、摘要与菜品数量，不打印令牌、图片 URL 或餐食内容：

```bash
uv run nutriathena-agent smoke \
  --task-id <authorized-task-uuid> \
  --attempt-id <authorized-attempt-uuid> \
  --trace-id <trace-id>
```

详细 HTTP/数据库契约、安全边界与内部架构设计请参阅 [`doc/README.md`](doc/README.md) 与 [`doc/architecture.md`](doc/architecture.md)。
