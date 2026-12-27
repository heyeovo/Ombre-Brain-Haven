# 环境变量参考

运行Haven本身不强制任何环境变量；部分能力有条件必填，例如启用CC唤醒调度需要下文「CC主动唤醒runner」两项。线上已不再使用`HAVEN_RELEASE_SHA`选择发布版本，无需配置或更新该变量。推荐只设置前4个核心密钥变量，其余配置通过`config.yaml`管理（支持Dashboard热更新，重启不丢失）。

## 核心密钥（建议设置）

| 变量名 | 默认 | 说明 |
|--------|------|------|
| `OMBRE_API_KEY` | — | 脱水/打标 LLM 的 API Key（覆盖 `dehydration.api_key`） |
| `OMBRE_EMBEDDING_API_KEY` | — | 向量嵌入 API Key（覆盖 `embedding.api_key`；留空复用 `OMBRE_API_KEY`） |
| `OMBRE_GATEWAY_TOKEN` | — | Gateway 的 Bearer 认证令牌 |
| `OMBRE_DASHBOARD_PASSWORD` | — | Dashboard 预设密码；设置后首次访问不弹设置向导，页面内"修改密码"禁用 |

## GPT 订阅聊天（Gateway，可选）

| 变量名 | 默认 | 说明 |
|--------|------|------|
| `OMBRE_GPT_KEY_FILE` | 未启用 | Gateway 与 Node 管理命令使用的独立密钥文件**绝对路径**。内容为一个 base64 编码的随机 32 字节 AES 密钥；Linux 下必须为普通文件、仅所有者可读（0400/0600），不能放在整个 buckets 数据目录内。通过单独 secret 挂载提供并独立备份，不提交 Git、不把密钥值放环境变量或日志。路径示例 `/run/secrets/haven-gpt-key` 仅为方案示例，并非当前线上配置。未设置时 GPT 功能关闭，原有线路不受影响。 |
| `OMBRE_GPT_LOCAL_KEY_FILE` | 未设置 | 仅非 Windows 本机 `login-transfer.mjs` 使用；同样是独立的 base64 32 字节密钥文件绝对路径，放在 `.local-auth` 目录外。Windows 辅助登录自动使用当前用户 DPAPI，不使用此变量。不是 Gateway 配置，也不可把 Windows 密文搬到 Linux。 |
| `OMBRE_GPT_TRANSPORT` | `websocket_full` | 仅Gateway读取。默认所有GPT聊天窗口及主动唤醒统一使用同连接WS全量发送，不使用previous_response_id，无需配置窗口名单。仅需手动回退时设置`http`，之后的新请求走原HTTP路径；不自动重发或切换进行中请求。其他值使服务启动失败，修改须重启生效。 |

授权密文布局、唯一刷新责任和接口见 [reference](docs/reference.md#GPT-订阅授权与传输gateway)；初始化及交接步骤见 [管理工具说明](integrations/gpt_subscription/README.md)。不配置长期固定 access token，也不继承 Platform API Key 作为备用付款线路。

## 脱水 / 打标模型

`config.yaml` 字段：`dehydration.*`

| 变量名 | 覆盖的 YAML 键 | 说明 |
|--------|----------------|------|
| `OMBRE_DEHYDRATION_MODEL` | `dehydration.model` | 脱水/打标/合并/拆分 LLM 模型（默认 `deepseek-chat`） |
| `OMBRE_MODEL` | 同上 | `OMBRE_DEHYDRATION_MODEL` 的别名，前者优先 |
| `OMBRE_DEHYDRATION_BASE_URL` | `dehydration.base_url` | 脱水 API Base URL |
| `OMBRE_BASE_URL` | `dehydration.base_url` | 同上（`OMBRE_DEHYDRATION_BASE_URL` 优先） |

## 向量嵌入

`config.yaml` 字段：`embedding.*`

| 变量名 | 覆盖的 YAML 键 | 说明 |
|--------|----------------|------|
| `OMBRE_EMBEDDING_MODEL` | `embedding.model` | 向量模型（默认 `Qwen/Qwen3-Embedding-4B`） |
| `OMBRE_EMBEDDING_BASE_URL` | `embedding.base_url` | 向量 API Base URL |
| `OMBRE_EMBEDDING_ENABLED` | `embedding.enabled` | 启用/关闭向量检索（`true`/`false`） |
| `OMBRE_EMBEDDING_MAX_CHARS` | `embedding.max_chars` | 单次向量化最大字符数（默认 6000） |
| `OMBRE_EMBEDDING_QUERY_INSTRUCTION` | `embedding.query_instruction` | 向量查询指令 prompt |

## 重排序

`config.yaml` 字段：`reranker.*`

| 变量名 | 覆盖的 YAML 键 | 说明 |
|--------|----------------|------|
| `OMBRE_RERANKER_MODEL` | `reranker.model` | 重排序模型 |
| `OMBRE_RERANKER_BASE_URL` | `reranker.base_url` | 重排序 API Base URL |
| `OMBRE_RERANKER_API_KEY` | `reranker.api_key` | 重排序 API Key |
| `OMBRE_RERANKER_ENABLED` | `reranker.enabled` | 启用/关闭重排序 |

## Gateway

`config.yaml` 字段：`gateway.*`

| 变量名 | 覆盖的 YAML 键 | 说明 |
|--------|----------------|------|
| `OMBRE_GATEWAY_HOST` | `gateway.host` | 监听地址 |
| `OMBRE_GATEWAY_PORT` | `gateway.port` | 监听端口 |
| `OMBRE_GATEWAY_UPSTREAM_BASE_URL` | `gateway.upstream_base_url` | 上游 API 地址 |
| `OMBRE_GATEWAY_UPSTREAM_MODEL` | `gateway.upstream_default_model` | 默认上游模型 |
| `OMBRE_GATEWAY_UPSTREAM_MODELS` | `gateway.upstream_models` | 可用模型列表（逗号分隔） |
| `OMBRE_GATEWAY_UPSTREAM_API_KEY` | — | 旧版单 upstream 的兜底 API Key；仅注入 Gateway，不得注入 Brain / Dashboard。多 upstream 优先使用各自的 `api_key_env` |
| `OMBRE_GATEWAY_ADMIN_URL` | — | 独立 Gateway 管理 API 地址，以 `/api/config` 结尾；Brain 的 GPT 对外转发亦由此派生目标地址，复用 `OMBRE_GATEWAY_TOKEN`，不在 Brain 另建授权实例 |
| `OMBRE_GATEWAY_DEBUG_TIMEOUT_SECONDS` | — | Gateway debug 请求超时（默认 30s） |
| `OMBRE_DOMAIN_SENTINEL_MODEL` | `gateway.domain_sentinel_model` | 领域哨兵模型 |
| `OMBRE_DOMAIN_SENTINEL_API_KEY` | — | 领域哨兵 API Key |

> `OMBRE_GATEWAY_TOKEN` 用于客户端 Bearer 认证和 Gateway Debug 端点访问。各 upstream 的 API key 通过 `gateway.upstreams[*].api_key_env` 分别指向独立环境变量。

## Persona / Reflection / Daily Review / Portrait / Dream

`config.yaml` 字段：`persona.*` / `reflection.*` / `daily_review.*` / `portrait.*` / `dream.*`

| 变量名 | 覆盖的 YAML 键 | 说明 |
|--------|----------------|------|
| `OMBRE_PERSONA_API_KEY` | `persona.api_key` | Persona 模型密钥 |
| `OMBRE_PERSONA_BASE_URL` | `persona.base_url` | Persona 模型地址 |
| `OMBRE_PERSONA_MODEL` | `persona.model` | Persona 模型名 |
| `OMBRE_REFLECTION_API_KEY` | `reflection.api_key` | Reflection 模型密钥 |
| `OMBRE_REFLECTION_BASE_URL` | `reflection.base_url` | Reflection 模型地址 |
| `OMBRE_REFLECTION_MODEL` | `reflection.model` | Reflection 模型名 |
| `OMBRE_REFLECTION_CANDIDATE_MODEL` | `reflection.daily_chat_memory_candidate_model` | 自动记忆候选模型 |
| `OMBRE_DAILY_REVIEW_API_KEY` | `daily_review.api_key` | 日回顾模型密钥；留空时复用 Reflection 密钥 |
| `OMBRE_DREAM_API_KEY` | `dream.api_key` | Dream 模型密钥 |
| `OMBRE_DREAM_BASE_URL` | `dream.base_url` | Dream 模型地址 |
| `OMBRE_DREAM_MODEL` | `dream.model` | Dream 模型名 |
| `OMBRE_DREAM_ENABLED` | `dream.enabled` | 启用/关闭夜梦 |

### 日回顾 / 每周轨迹的 Claude Pro runner

仅当 Dashboard「自动化与状态」把 `daily_review` 或 `weekly_journey` 明确选为 Claude Pro 时需要。两项任务的选择持久化在 Haven `state/automations.sqlite`；默认仍为 API，运行失败不会自动切换引擎。

| 变量名 | 注入位置 | 说明 |
|--------|----------|------|
| `OMBRE_AUTOMATION_PRO_RUNNER_URL` | Haven Brain | Dashboard 专用 runner 的完整 URL，例如内部或受 HTTPS 保护的 `https://dashboard.example/api/automation-pro-runner` |
| `OMBRE_AUTOMATION_PRO_RUNNER_TOKEN` | Haven Brain + Dashboard | 两端相同的随机共享密钥；只用于 runner Bearer 认证，不返回浏览器、不写数据库或 Git |

### CC 主动唤醒 runner

阶段 4 起，Haven Brain 每 30 秒从 `gateway_state.db` 领取到期的 CC wake，再调用 Dashboard 的受限后台 runner。两项均为必填；缺任一项时 scheduler 不启动。

| 变量名 | 注入位置 | 说明 |
|--------|----------|------|
| `OMBRE_AGENT_WAKE_RUNNER_URL` | Haven Brain | Dashboard wake runner 的完整 URL，例如 `https://dashboard.example/api/cc-agent-wake-runner` |
| `OMBRE_GPT_AGENT_WAKE_ENABLED` | Haven Brain，默认关闭 | `1` 才允许调度 GPT 主动唤醒。须在窗口 6 合并及 GPT 聊天可靠性验收完成后启用。 |
| `OMBRE_AGENT_WAKE_RUNNER_TOKEN` | Haven Brain + Dashboard | 两端相同的独立随机共享密钥；只用于 wake callback Bearer 认证，不返回浏览器、不写数据库或 Git |

## 存储路径

| 变量名 | 说明 |
|--------|------|
| `OMBRE_BUCKETS_DIR` | 记忆桶文件存放目录（默认 `./buckets`；Docker Volume 挂载时务必设置） |
| `OMBRE_STATE_DIR` | 运行状态目录（默认 `<buckets_dir>/../state`），含 embedding DB、portrait 等 |
| `OMBRE_RUNTIME_CONFIG_PATH` | 运行时配置路径（默认 `<state_dir>/config.runtime.yaml`） |
| `OMBRE_ENV_PATH` | Dashboard 持久密钥文件路径（默认 `<state_dir>/.env`；进程环境变量优先于该文件） |

## 传输与网络

| 变量名 | 说明 |
|--------|------|
| `OMBRE_TRANSPORT` | MCP 传输模式：`stdio` / `sse` / `streamable-http`（默认 `stdio`） |
| `OMBRE_PORT` | HTTP/SSE 模式监听端口（默认 `8000`） |

### Coolify VPS Compose 栈固定值

`compose.coolify.test.yml`保留旧配置供追溯，不能代替Coolify当前线上配置。用户于2026-11-30确认线上早已不使用`HAVEN_RELEASE_SHA`选择发布版本；该变量不是当前部署必填项，不要求用户查看或更新。下列为既有运行时约定，实际注入以Coolify配置为准；文件名、资源名和历史挂载路径中的`test`为迁移兼容名称，不代表它仍是非正式数据栈：

- Brain：`OMBRE_TRANSPORT=streamable-http`、`OMBRE_PORT=8000`、`OMBRE_BUCKETS_DIR=/data`、`OMBRE_STATE_DIR=/state`、`OMBRE_RUNTIME_CONFIG_PATH=/state/config.runtime.yaml`。
- 若启用两项自动化的 Pro 路线，Brain 还需注入 `OMBRE_AUTOMATION_PRO_RUNNER_URL` 与 `OMBRE_AUTOMATION_PRO_RUNNER_TOKEN`；Dashboard Application 只需注入同一个 `OMBRE_AUTOMATION_PRO_RUNNER_TOKEN`。
- CC 主动唤醒需为 Brain 注入 `OMBRE_AGENT_WAKE_RUNNER_URL` 与 `OMBRE_AGENT_WAKE_RUNNER_TOKEN`，Dashboard Application 注入相同的 `OMBRE_AGENT_WAKE_RUNNER_TOKEN`。
- Gateway：`OMBRE_GATEWAY_HOST=0.0.0.0`、`OMBRE_GATEWAY_PORT=8010`，并与 Brain 共用 `/data` 和 `/state`。
- Brain 通过 `OMBRE_GATEWAY_ADMIN_URL=http://haven-gateway:8010/api/config` 使用内部服务名连接 Gateway。
- 密钥变量只从 Coolify 环境注入；Compose 文件不包含真实值。上游模型密钥只允许注入 Gateway，Brain / Dashboard 不得接收。该栈不发布宿主机端口。
- 现行发布流程为推送`main`触发原有自动部署，无需手动更新SHA变量或重复核对构建来源；回滚另行确认，版本与健康验收见README「Coolify VPS Compose栈」。

## Claude App 公网 MCP API Key

仅注入 Brain。通过部署平台的 secret 管理密钥，样例 Compose 只透传引用。每次变更需让所有 Brain 实例重新加载环境。

| 变量名 | 说明 |
|--------|------|
| `OMBRE_CLAUDE_MCP_API_KEY` | 公网连接必填。建议用密码管理器生成 43 位以上高熵随机值，接受 32–128 位 ASCII 字母、数字、下划线、短横线。不得复用 Gateway、跑团、旧 OAuth 等密钥。缺失、为空或格式无效时拒绝公网请求。无定时过期，换值或清空后重建 Brain 使旧密钥失效。 |
| `OMBRE_MCP_INTERNAL_HOSTS` | 允许免密直连的额外内网主机名或 IP，逗号分隔，不带端口。默认含 haven-brain、brain、localhost、127.0.0.1、[::1]。只填受信内网实际使用的服务名称，不能填公网域名。 |
| `OMBRE_CHATGPT_OAUTH_PUBLIC_BASE_URL`、`OMBRE_CHATGPT_OAUTH_PROTECTED_HOSTS` | 沿用部署中已有的公开根地址和受保护主机名列表，仅用于从直连名单排除公网名称，不启用 OAuth。 |

旧 OAuth 客户端凭据、授权口令、访问和刷新令牌均不再用于登录。无需为此修改 GPT 订阅授权。

## Webhook

| 变量名 | 说明 |
|--------|------|
| `OMBRE_HOOK_URL` | Breath/Dream Webhook 推送地址（POST JSON），留空不推送 |
| `OMBRE_HOOK_SKIP` | 设为 `true`/`1`/`yes` 跳过 Webhook |

Webhook 推送格式（JSON）：

```json
{
  "event": "breath|dream|breath_hook|dream_hook",
  "timestamp": 1730000000.123,
  "payload": { ... }
}
```

失败仅 WARNING 日志记录，不影响主流程返回。

## 其他

| 变量名 | 说明 |
|--------|------|
| `OMBRE_AUTO_MERGE` | 已无效：hold 不再自动合并（2026-10-04），仍会被解析但无代码读取 |
| `OMBRE_MEMORY_WRITE_TOKEN` | 外部写入认证令牌（留空复用 `OMBRE_GATEWAY_TOKEN`） |
| `OMBRE_DIARY_MCP_URL` | 外部日记 MCP 地址 |
| `OMBRE_DIARY_MCP_TOKEN_ENV` | 外部日记 MCP 认证 Token 所在环境变量名 |
| `OMBRE_RECALL_DIAGNOSTICS_ENABLED` | 启用召回诊断日志（默认关闭） |
| `OMBRE_RECALL_DIAGNOSTICS_PATH` | 诊断日志路径 |
| `OMBRE_RECALL_DIAGNOSTICS_MAX_CANDIDATES` | 诊断日志最大候选数 |
| `OMBRE_SCORING_WARMTH_BOOST` | 评分暖度加成（见 `bucket_manager.py`） |

## Dashboard 持久配置

非秘密热更新写入 `<state_dir>/config.runtime.yaml`；Dashboard 中新输入的 API key 写入 `<state_dir>/.env`，启动时自动读取。Coolify 已直接配置的同名环境变量优先级最高，不会被持久文件覆盖。

## 跑团 MCP（Brain HTTP 端口）

| 变量名 | 默认 | 说明 |
|--------|------|------|
| `TRPG_PLAYER_MCP_TOKEN` | 空 | `/trpg/player/mcp` 的独立 Bearer；玩家固定言之视角 |
| `TRPG_DM_MCP_TOKEN` | 空 | `/trpg/dm/mcp` 的独立 Bearer；仅放在 Brain（验证端）与 trpg-dm 容器（客户端），不得放进 Dashboard |

未配置对应 token 时该端点一律 401；两者必须互不相同，且均不得等于 `OMBRE_GATEWAY_TOKEN`，重复配置也拒绝。Claude 公网 MCP 密钥 不能访问两套 MCP。Dashboard 服务端仅用已有 Gateway Bearer 调用 `/trpg/api/*`；浏览器不得取得这些密钥。部署时需要在 Brain 容器注入这两个变量，现有 Compose 不会自动转发新增变量，由发布维护者配置。

## Outlook 日历与 Microsoft To Do（Brain）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `OUTLOOK_CLIENT_ID` | 未配置 | 个人微软账户 Entra 应用的客户端 ID；只在 Brain 注入。未配置时相关工具和授权接口返回中文提示 |

应用账户类型选择「仅个人 Microsoft 账户」，开启「允许公共客户端流」，委托权限为 `Calendars.ReadWrite`、`Tasks.ReadWrite`、`User.Read`、`offline_access`。通过 consumers authority 的设备码授权，无 client secret、无 redirect URI。配置后以房间 Bearer 调用授权接口，按返回的登录地址和设备码完成授权；接口定义见 [reference](docs/reference.md#outlook-日历与提醒事项)。Coolify 保存的 Compose 需由发布维护者显式向 Brain 转发该变量，不能仅在 Service 环境变量列表填写而不注入容器。授权凭据保存在持久 state 卷，不存环境变量。

## 独立 GPT 工作 worker（可选，默认未启用）

| 变量 | 位置 / 默认 | 用途 |
|---|---|---|
| `GPT_WORK_WORKER_URL` | Gateway；空 | worker 私有 HTTP 地址，例如 `http://codex-work:9130`；不配置时拒绝新工作 |
| `GPT_WORK_CONTROL_TOKEN` | Gateway 与 worker；必填随机至少 32 字符 | 私有控制接口 Bearer；worker 中对应 `CODEX_WORK_CONTROL_TOKEN`，不得挂给工具 UID |
| `GPT_WORK_PROXY_URL` | Gateway；空 | 从 worker 可达的 Gateway 私有模型代理，如 `http://gateway:9124/v1`；只允许此部署指定地址 |
| `GPT_WORK_PROXY_HOST` | Gateway；默认 127.0.0.1 | 工作代理监听地址。跨容器部署时指定 Gateway 在专用控制网络中的地址，不能监听所有网卡。 |
| `GPT_WORK_PROXY_PORT` | Gateway；9124 | WS-only 代理监听端口，不发布公网；一个工作监督实例独占 |
| `CODEX_WORK_CONTROL_TOKEN` | worker；无默认 | 与 Gateway 控制令牌匹配；仅可信 supervisor 环境可读 |
| `CODEX_PROJECT_PROFILE` | worker；默认空 | 仅允许与 Gateway 服务端 profile 完全一致的工作窗口接入两个项目，须同时配置下项。取消配置会关闭 Git 中转，已有工作文件仍保留。 |
| `CODEX_PROJECT_TOKEN` | worker；默认空 | 只授权 heyeovo/ob-dashboard2 和 heyeovo/Ombre-Brain-Haven 的仓库内容读写令牌。由部署密钥注入，不放入 Git URL、原生工作环境或项目文件。不授予管理或工作流修改权限。 |
| `CODEX_WORK_PORT` | worker；9130 | 私有控制与 health 监听端口 |
| `CODEX_WORK_STATE` | worker；`/state` | root 独占监督日志/UID 映射目录；另固定 `/native` 原生历史卷和 `/workspaces` 工作卷 |

真实 SIWC 仍只使用既有 Gateway 授权及刷新锁。worker 仅得到每请求代理租约，不配置第二套 access/refresh token。部署边界和最小 capabilities 见 [worker README](integrations/codex_worker/README.md)。

### 临时真实验收监督进程专用（不配置到生产服务）

| 变量 | 默认 | 用途 |
|---|---|---|
| `WORK_ACCEPTANCE_AUTHORIZATION` | 无，缺失拒绝启动 | 本批明确授权的非秘密标识；仅验收预算 preloader 使用，不代表可自行申请新额度 |
| `WORK_ACCEPTANCE_LEDGER` | 无 | 独立预算账本绝对路径；新批次独占创建，不能指向或重置旧实验账本 |
| `WORK_ACCEPTANCE_TOKENIZER` | 无 | 临时安装的 js-tiktoken 模块绝对路径；发送前取 o200k_base/cl100k_base 较大估算并留额外余量 |
| `WORK_ACCEPTANCE_PROBE` | 未设置 | 仅隔离验收代理显式设 `1`，新账本最多 4 次上游请求（含预热）、累计输入估算限 50000、输出达到 1000 后禁止下一次。不可续批，输出阈值不能截断在途请求。 |
| `WORK_ACCEPTANCE_RESUME` | 未设置 | 仅显式设 `1` 才允许接续同一授权下已正常关闭、无未确认请求且未达上限的本批账本；保留累计计数与证据。缓存停止、未知请求、预算耗尽一律不能接续，不扩大或重置预算 |

验收 preloader 通过 Node 的 `--import` 只加载到临时模型代理，生产启动不使用它。批准批次的具体上限、任务和是否已消耗以当前 handoff 为准；测试脚本不会自动延长授权。
