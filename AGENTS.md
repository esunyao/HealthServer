# 项目总体阅读说明

> [!important]
>
> 1. 先了解整个项目背景、项目意图、项目意义、项目目的、研究背景与未来拓展性。
>
> 2. 必须秉持严谨态度，辩证地看待介绍文件；涉及行为、接口、配置和安全结论时以源码、配置、公开契约和测试证据为准。
>
> 3. 文档按位置各司其职，必须区分：
>    > [!note]
>    >
>    > `<模块>/doc/`：仓库公开的模块大体说明，供 AI 与一般读者快速建立认知，**不展开细节**。
>    >
>    > `<模块>/docp/`：全称 `doc-personal`，本地私有的子项目详细说明；AI **只读参考，不写入**。
>    >
>    > 根 `doc-project/`：特例，专门说明项目整体背景，本地私有，不提交。
>
> 4. 缺少项目背景时，先阅读根 `doc-project/`；缺少模块细节时，再按需阅读对应 `docp/`。
>
> 5. `docp/` 可帮助快速理解设计，但不能替代对当前源码和配置的关键事实核验。
>
> 6. 模块接口、配置、数据结构、架构或行为发生变化时，同步更新受影响模块的 `doc/`。
>
> 7. 继续阅读本文件其余章节。
>
> 8. git: 中文约定式提交

## 文档位置与命名

| 位置 | 内容 | 详细度 | 提交 | 维护者 |
|---|---|---|---|---|
| 根 `doc-project/` | **项目整体背景**（特例） | 不限 | 否 | 维护者 |
| `<模块>/docp/` | 子项目详细说明 | 很细 | 否 | 维护者 |
| `<模块>/doc/` | 模块大体说明 | 不写太细 | 是 | 维护者与 AI |
| `<模块>/AGENTS.md`（如 [`gateway/AGENTS.md`](./gateway/AGENTS.md)） | 模块导航与理解指南（面向 AI，只导航不新增规范） | 导航级 | 是 | 维护者与 AI |
| 模块根 `openapi.yaml`（如 [`Orion/openapi.yaml`](./Orion/openapi.yaml)、[`NutriMemo/openapi.yaml`](./NutriMemo/openapi.yaml)） | HTTP 接口字段契约 | 以契约为准 | 是 | 维护者 |
| `integration-contracts/src/main/resources/{schema,asyncapi}` | 跨服务事件契约 | 以契约为准 | 是 | 维护者 |
| 根 `AGENTS.md` | 本文件，规范的唯一来源 | — | 是 | 维护者与 AI |
| 根或模块 `CLAUDE.md` | 兼容存根，指向根 `AGENTS.md`、`<模块>/AGENTS.md` 与本模块本地说明 | — | 是 | 同 `AGENTS.md` |

- 每个模块的 `doc/README.md` 是公开入口；只有确有必要时才增加主题文件。
- 每个模块的 `AGENTS.md` 是 AI 导航入口：写「读什么、去哪找、边界在哪」，不复制规范、不维护第二套规则；规范、契约与细节以根 `AGENTS.md`、`doc/`、`openapi.yaml`、`integration-contracts` 与源码为准。
- 公开文档文件名使用小写英文、单数，不加日期和版本前缀；`README.md` 是入口文件的固定例外。
- `docp/` 的组织方式、文件名和文件头由维护者自行决定，AI 不代为规定，也不写入。
- `doc-project/` 是项目背景特例，不受公开文档命名规则约束。
- 所有模块级 `CLAUDE.md` 若存在，必须是相同格式的两行兼容存根（指向根 `AGENTS.md`、`<模块>/AGENTS.md` 与本模块的本地说明；无 `doc/` 的目录用其本地说明文件，如 `AgentDeveloper/skills/README.md`），不维护第二套规则。

## 仓库速查

### 模块

| 模块 | Gradle 模块名 | 默认端口 | 端口变量 | 技术栈 | 职责 |
|---|---|---:|---|---|---|
| [`gateway/`](./gateway/AGENTS.md) | `gateway` | 8091 | `SERVER_PORT` | Spring Cloud Gateway WebFlux + Authentik OIDC | API 网关：路由、限流、日志、认证预处理 |
| [`Orion/`](./Orion/AGENTS.md) | `orion` | 8090 | `SERVER_PORT` | WebMVC + MyBatis-Plus + PostgreSQL + S3 兼容存储 | 用户身份、画像、健康记录、头像文件 |
| [`NutriMemo/`](./NutriMemo/AGENTS.md) | `nutrimemo` | 8099 | `SERVER_PORT` | WebMVC + PostgreSQL + Kafka | 拍照膳食采集、餐次与营养汇总 |
| [`HealthMind/`](./HealthMind/AGENTS.md) | `healthmind` | 8100 | `HEALTHMIND_PORT` | Spring AI MCP（STREAMABLE）+ 自托管 Agent HTTP + PostgreSQL + Kafka | AI 编排：任务状态、契约校验、事件投递、MCP 授权 |
| [`integration-contracts/`](./integration-contracts/AGENTS.md) | `integration-contracts` | — | — | JSON Schema + AsyncAPI + Kotlin 数据类 | 跨服务事件契约的单一来源 |
| [`HealthMindControl/`](./HealthMindControl/AGENTS.md) | 非 Gradle 模块 | 8765 | `HMC_PORT` | FastAPI + Jinja2 + 原生 ES modules（Python `>=3.12,<3.13`） | 本地运维控制台，仅监听 `127.0.0.1` |
| [`AgentDeveloper/`](./AgentDeveloper/AGENTS.md) | 非 Gradle 模块 | — | — | 原 Dify 膳食分析技能资产（`SKILL.md` + `evals/`） | 营养提示词与评测资产，NutriAthenaAgent 继续复用 |
| [`NutriAthenaAgent/`](./NutriAthenaAgent/AGENTS.md) | 非 Gradle 模块 | 8101 | `NUTRIATHENA_PORT` | FastAPI + PostgreSQL + LangGraph/DeepAgents（Python 3.11，uv） | HealthMind-compatible 持久化 Agent run 与餐食分析运行端 |

> Gradle 项目名为小写；目录名 `Orion` 对应 `:orion`。模块名即链接：点击进入该模块的 `AGENTS.md`（模块导航），再向下到 `doc/`、契约与源码。

> 当前 HMC 模型版本管理页面仍面向旧模型，尚不支持本轮接入的 Agent release（新运行端）；数据构造 SQL 也未适配。本轮不修改 HMC，也不通过 HMC 登记或晋升 Agent release。

### 路由（Gateway → 后端）

| 路径模式 | 目标服务 | 说明 |
|---|---|---|
| `/v1/auth/**`、`/v1/files/avatar/**`、`/v1/users/**` | `lb://Orion` | Gateway 配置中存在；`/v1/auth/**` 与 Orion 当前 OpenAPI 的接口清单关系仍待确认 |
| `/v1/nutri/**` | `lb://NutriMemo` | NutriMemo 对外 API |

路由经 Nacos 服务发现以 `lb://` 协议解析实例地址；每个路由附加 `X-Gateway-Source: HealthServer-Gateway`。

### 技术栈

| 组件 | 版本 |
|---|---|
| Kotlin | 2.3.21 |
| Spring Boot | 4.1.0 |
| Spring Cloud | 2025.1.2 |
| Spring Cloud Alibaba | 2025.1.0.0 |
| Java | 21（toolchain） |
| Gradle | 9.6.1（wrapper） |

### 常用命令

在仓库根目录执行，并确保 `JAVA_HOME` 指向 JDK 21：

```bash
./gradlew build
./gradlew test
./gradlew :gateway:bootRun
./gradlew :orion:bootRun
./gradlew :nutrimemo:bootRun
./gradlew :healthmind:bootRun
./gradlew :orion:test
./gradlew clean
```

`HealthMindControl` 不是 Gradle 模块；其 Python 版本、依赖和测试入口见 [`HealthMindControl/README.md`](./HealthMindControl/README.md)，模块导航见 [`HealthMindControl/AGENTS.md`](./HealthMindControl/AGENTS.md)。`AgentDeveloper` 同样不是 Gradle 模块，保留原 Dify 提示词/评测资产并由 NutriAthenaAgent 复用，说明见 [`AgentDeveloper/AGENTS.md`](./AgentDeveloper/AGENTS.md)。

原 `AgentDevelop/` 学习样板目录已从仓库根目录移除；两个 LangGraph/LangChain 教学示例现保留在 [`NutriAthenaAgent/README.md`](./NutriAthenaAgent/README.md)。NutriAthenaAgent 还承担 HealthMind 的持久化 Agent run 运行职责。

## 项目背景与不可变边界

本仓库是企业级项目 HealthServer 的服务端：睡眠、膳食等多个 App 共用一套 SSO 单点登录；本仓库偏饮食膳食 App 的后端，同时也作为其他应用的后端。三个核心服务的分工（项目背景结论）：

| 服务 | 角色 |
|---|---|
| `Orion` | 用户画像系统：提供全方位的用户基础画像（年龄、体重等由 Orion 提供） |
| `NutriMemo` | 营养膳食核心业务（相当于剔除 AI 的营养后端）：餐食记录与统计 |
| `HealthMind` | 所有 App 的通用 AI 能力层：以 MCP 向各后端取数，对接 Dify 完成 AI 相关的请求、处理与运行 |

完整背景（服务架构、技术栈、跨服务 m2m 时序、Inbox/Outbox 状态、Dify 结构化输出规范）见根 [`doc-project/README.md`](./doc-project/README.md) 及其引用的文档；AI 分析链路的逐阶段状态见 [`HealthMindControl/doc/analysis-chain.md`](./HealthMindControl/doc/analysis-chain.md)。

> [!important]
> 以下内容是仓库边界，不可变动：
>
> 1. 项目背景（根 `doc-project/`，本地私有、不提交）不可变动。
> 2. 本文件「# 项目总体阅读说明」一节逐字不可变动。
> 3. `docp/` 是私有详细说明，AI 只读参考、不写入。
> 4. 模块接口、配置、数据结构、架构或行为发生变化时，同步更新该模块的 `doc/` 与 `AGENTS.md`。

## 阅读导航（按需阅读，不通读全仓）

**本文件是文档链接树的根**：模块入口、契约与关键脚本都可以从本文件的链接逐层向下到达——根 `AGENTS.md` → 模块 `AGENTS.md`（模块速查表）→ 模块 `doc/README.md` 与源码（模块 `AGENTS.md` 内的「任务 → 读什么」索引）。只读到一个文件的 AI 应顺着链接找到其余全部内容，不依赖目录猜测。

原则：先建立全局背景与框架认知，再按任务只读必要部分。不了解项目背景和跨服务框架不要动手，但也不以「读完整仓库」作为开始工作的前提。

| 场景 | 阅读顺序 |
|---|---|
| 首次接触项目 | 本文件「项目总体阅读说明」→ [`doc-project/README.md`](./doc-project/README.md)（背景，本地私有）→ 本文件「仓库速查」→ 目标模块 `AGENTS.md` |
| 修改某模块 | 目标模块 `AGENTS.md` 的「任务 → 读什么」索引 → 索引列出的少量文件 → 受影响模块的 `doc/` |
| 跨服务链路与事件 | [`integration-contracts/doc/README.md`](./integration-contracts/doc/README.md) 与 `integration-contracts/src/main/resources/{schema,asyncapi}` → 链路两端模块的 `AGENTS.md` → [`HealthMindControl/doc/analysis-chain.md`](./HealthMindControl/doc/analysis-chain.md) |
| 排查 AI 分析链路故障 | [`analysis-chain.md` 的「故障定位顺序」](./HealthMindControl/doc/analysis-chain.md) → 相关模块 `AGENTS.md` 的「关键事实与易错点」 |
| 只需模块概览 | `<模块>/doc/README.md`；还需要设计细节再读维护者本地的 `<模块>/docp/`（只读，不写入） |

各模块 `AGENTS.md` 是进入该模块的最短路径；它们只做导航，规范与契约以根 `AGENTS.md`、`doc/`、`openapi.yaml` 和 `integration-contracts` 为准。

> [!note]
> **本地私有层缺失时的降级路径**：`doc-project/` 与 `<模块>/docp/` 都被 `.gitignore` 排除，**在新克隆、CI 或其他机器上并不存在**。此时上表「首次接触项目」的第二站不可达，属正常情况，**不阻塞工作**——改为：
>
> 1. 读本文件「项目背景与不可变边界」一节的内联服务角色表（Orion / NutriMemo / HealthMind 分工）；
> 2. 读目标模块 `doc/README.md` 建立该模块概览；
> 3. 涉及跨服务链路的细节，改以下列**已提交**内容为准：`integration-contracts` 的 schema/AsyncAPI、各模块 `openapi.yaml` 与源码。
>
> 凡文档中以「私有」「不提交」标注的路径同理处理；不要因为找不到它们而停下，也不要据此猜测其内容。

## Repository Guidelines

### 项目结构

Kotlin 源码位于各模块 `src/main/kotlin`，资源位于 `src/main/resources`，测试位于 `src/test/kotlin`；数据库迁移位于各模块 `src/main/resources/db/migration`。共享构建与依赖管理在根 [`build.gradle`](./build.gradle)，模块注册在 [`settings.gradle`](./settings.gradle)。改动某模块架构前，先阅读该模块的 `AGENTS.md`（导航）与 `doc/README.md`（概览）。

### 代码风格与命名

Kotlin 使用四空格缩进和惯用空安全写法；类与对象用 `PascalCase`，函数与属性用 `camelCase`，常量用 `UPPER_SNAKE_CASE`，测试类以 `Test` 结尾。Kotlin 默认包名遵循 `cn.esuny.<模块>`；`integration-contracts` 使用 `cn.esuny.contracts`，HealthMindControl 为 Python 项目。控制器、服务、映射器、模型与配置保持在既有包内。注释简洁，需要解释时使用中文。保留项目既有 Jackson 版本边界和响应式/Servlet 边界。

### 测试

测试使用 JUnit 5、Kotlin test；Orion、NutriMemo、HealthMind 使用 MockK，HealthMind 另使用 Testcontainers 与 MockWebServer。服务与工具优先写聚焦的单元测试，HTTP 契约使用 web/controller 测试。测试放在 `src/test/kotlin` 下与生产代码对应的包中，并以被测类型命名。先运行受影响模块测试，再运行 `./gradlew test`；当前未配置覆盖率阈值。

### 提交与 PR

提交信息使用约定式提交（Conventional Commits）：`<type>(<scope>): <简短摘要>`。

- `type` 取值：`feat`、`fix`、`docs`、`refactor`、`test`、`chore`、`perf`、`build`、`ci`、`revert`。
- `scope` 可选，用受影响的模块名：`gateway`、`orion`、`nutrimemo`、`healthmind`、`integration-contracts`、`healthmind-control`、`agentdeveloper`。
- 摘要使用简短祈使句，不加句号；破坏性变更在 type/scope 后加 `!` 并在正文说明影响面与迁移方式。
- 每次提交聚焦一件事。PR 说明行为变化、受影响模块、关联议题或计划和验证命令；外部可见变化附 API 示例或截图。涉及 PostgreSQL、Nacos、Kafka、Authentik、Dify 或对象存储的改动必须说明所需环境。

### 安全与配置

JWT 密钥、数据库口令、OAuth Client Secret、Dify API Key 与 S3/RustFS 配置只放在本地或部署配置中，不进入源码控制。运行配置中的外部地址、issuer、数据库、Kafka、Nacos、Dify 和内部服务 URL 全部通过 `.env`、环境变量或 Nacos 注入；被跟踪文件使用空值或不可连接的示例占位符，不写内网地址与真实凭据。测试资源中的 loopback 地址必须明确属于测试。改动认证、网关过滤器、迁移或文件存储时，补充回归测试，并验证令牌类型、用户身份头、schema 变更与错误响应。