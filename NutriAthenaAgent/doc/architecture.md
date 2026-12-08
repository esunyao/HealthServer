# NutriAthenaAgent — 架构设计与配置参考

本文档说明 `NutriAthenaAgent` 的分层架构、核心组件职责、Run 状态机、餐食分析执行流水线与全量配置项映射。外部 HTTP 与持久化契约见 [`README.md`](README.md)。

## 分层架构与依赖方向

项目采用清晰的端口/适配器分层架构，所有依赖严格保持有向无环（DAG）：

```mermaid
flowchart TD
    CLI["cli (命令分发 / SmokeRunner)"] --> Runtime["runtime (RuntimeManager / artifact / paths)"]
    API["api (FastAPI 路由 / 认证依赖 / 错误映射)"] --> Runtime
    Runtime --> Exec["execution (RunService / DurableWorker / ports)"]
    Runtime --> Storage["storage (PostgresRunRepository / DatabasePool / migrations)"]
    Runtime --> Meal["meal (LangChainMealRunner / agent / prompt / contract)"]
    Runtime --> Integ["integrations (TokenVerifier / OAuth / MCP / media / model)"]
    Exec -->|"依赖抽象 Protocol"| Ports["execution.ports (RunRepository / MealRunner / ResultValidator)"]
    Storage -.->|"实现"| Ports
    Meal -.->|"实现"| Ports
    Meal --> Integ
    CLI -.-> Config["config (纯解析器与不可变 Settings)"]
    Runtime -.-> Config
    API -.-> Obs["observability (LoggingManager / redaction / callback)"]
    Exec -.-> Obs
    Meal -.-> Obs
    Integ -.-> Obs
```

关键依赖纪律：
1. **统一装配中心**：`runtime.RuntimeManager` 是唯一负责组装依赖与管理资源生命周期（数据库连接池、后台 Worker 协程、`/healthz` 探活状态）的管理者；`api/app.py` 仅将单一 `RuntimeManager` 挂载到 `app.state.runtime`。
2. **传输与框架解耦**：`execution/` 仅抛出领域异常（`ConflictError`、`NotFoundError`、`ResultExpiredError`、`RunTerminalError`），由 `api/app.py` 统一翻译为 HTTP 状态码；`integrations/auth.py` 抛出框架无关的 `AuthenticationError`，由 `api/dependencies.py` 翻译为 HTTP 401。
3. **无反向循环依赖**：`observability` 仅依赖自身与 `runtime.paths`，绝不导入 `config`（通过 `LoggingConfig` 结构协议解耦）；低层适配器绝不导入 `api`、`cli` 或 `runtime.manager`。
4. **零全局环境污染**：`config.loader.resolve_config_env()` 以纯字典合并配置，不写入 `os.environ`；CLI `--debug` 经函数参数显式传递。

## 核心组件职责

| 包 | 核心模块与类型 | 职责 |
|---|---|---|
| `cli` | `parser.py`、`commands.py`、`smoke.py` (`SmokeRunner`) | CLI 参数解析、表驱动命令分发、退出码管理、安全 OAuth 冒烟对账 |
| `api` | `app.py`、`dependencies.py`、`middleware.py`、`schemas.py`、`routes/` | FastAPI 适配、JWT 认证依赖、请求日志中间件、领域异常映射、协议 DTO |
| `runtime` | `manager.py` (`RuntimeManager`、`migrate_database`)、`artifact.py`、`paths.py` | 依赖装配、`AsyncExitStack` 生命周期与失败回滚、`/healthz` 探活去重、制品 SHA-256 计算、包根路径锚点 |
| `execution` | `service.py` (`RunService`)、`worker.py` (`DurableWorker`、`_LeaseHeartbeat`)、`ports.py`、`types.py` | 线程/Run 幂等协调、规范化 JSON 哈希、持久化 Worker 轮询/心跳/超时/取消与 Fencing 写入 |
| `storage` | `pool.py` (`DatabasePool`)、`repository.py` (`PostgresRunRepository`)、`migrations.py` | 基于组合的 psycopg 连接池管理、线程/Run/租约/留存 SQL 持久化、`CHAR(64)` 边界规整、校验和迁移 |
| `integrations` | `auth.py`、`media.py`、`model.py`、`mcp/` (`HealthMindMcpSession`、`AttemptContextToolset`) | JWKS 验签、共享 OAuth `client_credentials` 换票、白名单流式图片下载、视觉模型装配、MCP 会话与单次工具守卫 |
| `meal` | `runner.py` (`LangChainMealRunner`)、`agent.py`、`prompt.py`、`input.py`、`contract.py`、`refinement.py`、`release_schema.py` | 双模式餐食分析编排（整餐分析与锁定菜品估残）、LangChain `create_agent()` 构造、技能 Prompt 组装、确定性估残计算与候选 `oneOf` 契约投影 |
| `config` | `models.py`、`loader.py` | 不可变配置值对象与纯函数多源配置解析 |
| `observability` | `logging.py` (`LoggingManager`)、`formatting.py`、`redaction.py`、`exceptions.py`、`tracer.py`、`callback.py` | 线程安全 Loguru sink 管理、文本/JSON 渲染、敏感字段脱敏、异常链摘要、LangChain 异步回调追踪 |
| `examples` | `basic_graph.py`、`simple_agent.py` | 保留的离线 LangGraph 与最小 LangChain Agent 教学示例 |

## Run 状态机与 Worker 租约 Fencing

```mermaid
stateDiagram-v2
    [*] --> pending : "POST /threads/{id}/runs (幂等落库)"
    pending --> interrupted : "POST /runs/{id}/cancel (立即取消, CANCELLED)"
    pending --> running : "Worker claim_pending (身份全匹配 + SKIP LOCKED, lease_version+1)"
    running --> success : "finish_success (租约有效且未取消, 写入结果与 24h 过期)"
    running --> error : "finish_terminal (身份错配 / 模型异常 / 超时 / 契约异常)"
    running --> interrupted : "cancel_requested 生效 或 interrupt_expired_leases (不重放)"
    success --> [*] : "24h 清空 result_payload; 180d 清理墓碑与孤儿 thread"
    error --> [*] : "180d 清理墓碑与孤儿 thread"
    interrupted --> [*] : "180d 清理墓碑与孤儿 thread"
```

租约与并发不变量：
- **四项身份双重核验**：SQL `claim_pending` 仅筛选 `release_id`、`agent_deployment_key`、`agent_assistant_id`、`agent_artifact_sha256` 与本实例一致的 `pending` 记录；领取后在调用模型前再次核验，错配则通过当前租约以 `RUN_IDENTITY_MISMATCH` 终止。
- **心跳与主动中止**：`_LeaseHeartbeat` 按 `max(1s, lease_seconds / 3)` 续租；一旦检测到租约失效、续租异常或 `cancel_requested_at` 置位，立即取消执行中的分析协程。
- **Fencing 终态写入**：`finish_success` 与 `finish_terminal` 均以 `WHERE run_id = ? AND status = 'running' AND lease_owner = ? AND lease_version = ? AND lease_expires_at > now()` 保护；若期间收到取消请求，即使分析刚完成也会在 SQL 原子切换为 `interrupted / CANCELLED` 且丢弃结果。

## 餐食分析执行流水线

```mermaid
sequenceDiagram
    participant HM as HealthMind
    participant API as FastAPI / RunService
    participant DB as PostgreSQL (nutriathena_agent)
    participant W as DurableWorker
    participant R as LangChainMealRunner
    participant MCP as HealthMind MCP (/mcp)
    participant LLM as Vision Model

    HM->>API: POST /threads + POST /threads/{attempt_id}/runs
    API->>DB: 校验四项身份与请求哈希，幂等写入 pending run
    W->>DB: 维护清理 + FOR UPDATE SKIP LOCKED 领取 run (lease_version+1)
    W->>R: run(task_id, attempt_id, trace_id)
    R->>MCP: OAuth 换票 + Streamable HTTP 连接 + list_tools
    R->>MCP: 预取 capture_context (_meta.tool_call_id = UUIDv5)
    R->>R: 按主机白名单与体积/魔数上限内存下载图片
    alt 餐后估残模式 (portion_refinement)
        alt 图片缺失或下载失败
            R-->>W: 抛出异常终止（不走全量 NeedsReview）
        else 图片就绪
            R->>LLM: 轻量估残 Prompt + 按序图片与锁定 existing_items
            LLM-->>R: 返回图片阶段与逐菜剩余克重 JSON
            R->>R: Python 确定性校验子集、1.05x 上限与 Decimal 比例计算
            R-->>W: PortionRefinement 输出（无餐后图为空更新）
        end
    else 全量分析模式 (full_analysis)
        alt 图片缺失或下载/校验失败
            R-->>W: NeedsReview(IMAGE_UNAVAILABLE)
        else 图片就绪
            R->>LLM: LangChain create_agent (仅注册 capture_context / nutrition_context)
            LLM->>R: 调用 capture_context → 返回脱敏缓存 JSON
            LLM->>MCP: 调用 nutrition_context (_meta.tool_call_id = UUIDv5)
            MCP-->>LLM: 返回脱敏营养上下文 JSON
            LLM-->>R: 返回最终 JSON 文本
            R->>R: 核验双工具与契约（缺餐前照拒收 MISSING_BEFORE_MEAL_IMAGE；非法降级 CONTRACT_INVALID）
            R-->>W: MealAnalysis 或 NeedsReview dict
        end
    end
    W->>DB: 二次契约校验 + 计算 canonical_sha256 + Fencing 写入 success
    HM->>API: GET /runs/{run_id} → GET /runs/{run_id}/wait
    API-->>HM: {"output": ...}
```

## 配置参考

优先级：**CLI 显式参数 > 进程环境变量 > `.env` > `config.yaml` > 默认值**。设置 `NUTRIATHENA_SKIP_LOCAL_CONFIG=1` 可跳过本地 `.env` 与 `config.yaml`（离线测试默认启用）。

### 服务与数据库配置（`serve` / `migrate`）

| YAML 键 | 环境变量 | 必填 / 范围 | 默认值 | 说明 |
|---|---|---|---|---|
| `host` | `NUTRIATHENA_HOST` | 字符串 | `0.0.0.0` | HTTP 监听地址 |
| `port` | `NUTRIATHENA_PORT` | 整数 `1–65535` | `8101` | HTTP 监听端口 |
| `database.url` | `NUTRIATHENA_DATABASE_URL` | 必填（`serve`/`migrate`） | — | PostgreSQL DSN |
| `release_id` | `NUTRIATHENA_RELEASE_ID` | 必填 UUID | — | HealthMind 登记的 release UUID |
| `deployment_key` | `NUTRIATHENA_DEPLOYMENT_KEY` | 必填非空 | — | 与 HealthMind `deployments` 键对齐 |
| `assistant_id` | `NUTRIATHENA_ASSISTANT_ID` | 必填非空 | — | 与 release `agent_assistant_id` 一致 |
| `oauth.issuer` | `NUTRIATHENA_OAUTH_ISSUER` | 必填非空 | — | 入站 Bearer JWT 签发方 |
| `oauth.jwks_url` | `NUTRIATHENA_OAUTH_JWKS_URL` | 必填非空 | — | 入站 JWT 验签 JWKS 地址 |
| `oauth.audience` | `NUTRIATHENA_OAUTH_AUDIENCE` | 字符串 | `healthmind-agent` | 期望 JWT `aud` |
| `oauth.client_id` | `NUTRIATHENA_OAUTH_CLIENT_ID` | 字符串 | `healthmind-agent` | 允许调用方 `azp`/`client_id` |
| `oauth.scope` | `NUTRIATHENA_OAUTH_SCOPE` | 字符串 | `healthmind.agent.run` | 要求权限范围 |
| `worker.poll_seconds` | `NUTRIATHENA_WORKER_POLL_SECONDS` | 浮点 `0.05–30` | `0.5` | 空闲轮询间隔（秒） |
| `lease_seconds` | `NUTRIATHENA_LEASE_SECONDS` | 整数 `10–3600` | `90` | Worker 单次租约时长（秒） |
| `run_timeout_seconds` | `NUTRIATHENA_RUN_TIMEOUT_SECONDS` | 整数 `5–7200` | `600` | 单次分析执行超时（秒） |
| `result_retention_hours` | `NUTRIATHENA_RESULT_RETENTION_HOURS` | 整数 `24–720` | `24` | 成功结果留存时长（小时） |
| `row_retention_days` | `NUTRIATHENA_ROW_RETENTION_DAYS` | 整数 `180–3650` | `180` | 墓碑与线程留存时长（天） |

### 模型、MCP 与媒体配置（`serve` Worker / `meal` / `agent`）

| YAML 键 | 环境变量 | 必填 / 范围 | 默认值 | 说明 |
|---|---|---|---|---|
| `model.api_key` | `NUTRIATHENA_MODEL_API_KEY` | 必填非空 | — | OpenAI 兼容模型 API Key |
| `model.base_url` | `NUTRIATHENA_MODEL_BASE_URL` | 必填非空 | — | OpenAI 兼容模型 Base URL |
| `model.id` | `NUTRIATHENA_MODEL_ID` | 非空字符串（`agent` 示例） | `deepseek-chat` | 教学示例模型 ID |
| `meal.model_id` | `NUTRIATHENA_MEAL_MODEL_ID` | 必填非空（餐食分析） | — | 支持图片输入的视觉模型 ID |
| `mcp.url` | `NUTRIATHENA_MCP_URL` | 必填非空 | — | HealthMind MCP 端点 URL |
| `mcp.oauth_token_url` | `NUTRIATHENA_MCP_OAUTH_TOKEN_URL` | 必填非空 | — | MCP 客户端 OAuth Token 端点 |
| `mcp.client_id` | `NUTRIATHENA_MCP_CLIENT_ID` | 必填非空 | — | MCP 服务身份（如 `langgraph-healthmind`） |
| `mcp.client_secret` | `NUTRIATHENA_MCP_CLIENT_SECRET` | 必填非空 | — | MCP OAuth Client Secret |
| `mcp.scopes` | `NUTRIATHENA_MCP_SCOPES` | 空格分隔字符串 | 两个只读 tool scope | MCP 请求权限范围 |
| `media.allowed_hosts` | `NUTRIATHENA_MEDIA_ALLOWED_HOSTS` | 逗号分隔 / YAML 列表 | 空（拒绝下载） | 签名图片下载主机白名单（支持 `*.domain`、`*`） |

### 日志、调试与冒烟配置

| YAML 键 | 环境变量 | 可选值 / 范围 | 默认值 | 说明 |
|---|---|---|---|---|
| `log.level` | `NUTRIATHENA_LOG_LEVEL` | `TRACE`..`CRITICAL` | `INFO` | 基础日志级别（`debug != off` 时降为 `DEBUG`） |
| `log.format` | `NUTRIATHENA_LOG_FORMAT` | `text` / `json` | `text` | 输出格式 |
| `log.color` | `NUTRIATHENA_LOG_COLOR` | `auto` / `always` / `never` | `auto` | 控制台着色策略（文件与 JSON 恒无色） |
| `log.file` | `NUTRIATHENA_LOG_FILE` | 文件路径（相对模块根） | 空（不写文件） | 启用 10 MB 轮转、保留 7 天的文件 sink |
| `debug` | `NUTRIATHENA_DEBUG` | `off` / `trace` / `full` | `off` | 调试轨迹级别（YAML 中建议加引号 `"off"`） |
| `smoke.base_url` | `NUTRIATHENA_SMOKE_BASE_URL` | URL | `http://127.0.0.1:<port>` | 冒烟目标 Agent 地址 |
| `smoke.token_url` | `NUTRIATHENA_SMOKE_TOKEN_URL` | 必填（`smoke`） | — | 冒烟 OAuth Token 端点 |
| `smoke.client_id` | `NUTRIATHENA_SMOKE_CLIENT_ID` | 必填（`smoke`） | — | 冒烟 OAuth Client ID |
| `smoke.client_secret` | `NUTRIATHENA_SMOKE_CLIENT_SECRET` | 必填（`smoke`） | — | 冒烟 OAuth Client Secret |
| `smoke.scope` | `NUTRIATHENA_SMOKE_SCOPE` | 字符串 | 同 `oauth.scope` | 冒烟请求 scope |
| `smoke.timeout_seconds` | `NUTRIATHENA_SMOKE_TIMEOUT_SECONDS` | 整数 `1–7200` | `660` | 冒烟总等待超时（秒） |
