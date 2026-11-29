# NutriAthenaAgent — 测试导航

> 上级入口：[模块 AGENTS.md](../AGENTS.md)。[`conftest.py`](./conftest.py) 自动启用 `NUTRIATHENA_SKIP_LOCAL_CONFIG=1` 并隔离 Loguru 与 stdlib 日志状态。

## 测试目录地图

| 目录 | 覆盖范围 |
|---|---|
| [`contract/`](./contract/) | 共享 Agent Protocol 夹具对齐、HTTP 终态与健康探活、提示词与结果 Schema 基线锁定 |
| [`runtime/`](./runtime/) | `RuntimeManager` 资源所有权/启动回滚/探活去重与 `compute_artifact_sha256` |
| [`config/`](./config/) | 多源配置优先级、无 `os.environ` 污染、严格整数与边界校验、报错脱敏 |
| [`cli/`](./cli/) | CLI 命令分发、进程退出码、`SmokeRunner` 对账与输出脱敏 |
| [`execution/`](./execution/) | `DurableWorker` 领取、身份复核、心跳丢租约、取消、超时与 Fencing |
| [`storage/`](./storage/) | 迁移校验和与锁标识、`PostgresRunRepository` 协议签名、隔离 PostgreSQL 17 集成测试 |
| [`integrations/`](./integrations/) | `TokenVerifier`、共享 OAuth 换票、白名单图片下载、`HealthMindMcpSession` 与工具守卫、模型装配 |
| [`meal/`](./meal/) | 假模型真实 LangChain 双工具循环、缺图/非法 JSON 降级、提示词注入隔离与结果契约 |
| [`observability/`](./observability/) | `LoggingManager`、格式/颜色/轮转、脱敏、异常链与 `ValidationError` 摘要、异步/线程上下文隔离、LangChain 回调 |
| [`examples/`](./examples/) | 离线 LangGraph 示例与最小工具 Agent 示例 |

## 执行方式

```bash
NUTRIATHENA_SKIP_LOCAL_CONFIG=1 uv run pytest -q -m "not integration"
uv run pytest -q -m integration
```

- 离线测试通过 `conftest.py` 阻断真实网络调用，仅使用合成夹具；HTTP 契约测试直接读取仓库 [`integration-contracts/src/main/resources/agent-protocol/v1/`](../../integration-contracts/src/main/resources/agent-protocol/v1/)，禁止复制第二份夹具。
- PostgreSQL 集成测试仅启停隔离的临时 `postgres:17-alpine` 容器，绝不连接本地或生产数据库。
