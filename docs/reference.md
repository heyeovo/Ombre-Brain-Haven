# Ombre-Brain-Haven 查表资料

> 从原 `CLAUDE.md` 搬来的查表内容（2026-09-27）：模块、配置、REST 路由、实现细节、调试命令。不通读：先 Grep 关键词，再按行读。
> 入口和硬规矩在 `AGENTS.md`；系统总览 / 部署以 `README.md` 为准，环境变量以 `ENV_VARS.md` 为准。

## 项目概述

Ombre Brain 是 AI 长期情绪记忆系统后端。当前为 Haven/Rain Fork：Python FastMCP + Starlette，**Brain（`server.py`）与 Gateway（`gateway.py`）双进程**，和前端 ob-dashboard2（Next.js 16）一起部署在 VPS，由 Coolify 管理（部署细节见 `README.md`「部署」与 `ENV_VARS.md`）。

- **仓库**：github.com/heyeovo/Ombre-Brain-Haven
- **前端仓库**：github.com/heyeovo/ob-dashboard2

## 技术栈

- **语言**：Python 3.10+
- **框架**：FastMCP + Starlette（HTTP 模式）
- **关键依赖**：jieba（中文分词）、httpx（LLM API 调用）、PyYAML、mcp（版本约束见 requirements.txt）
- **LLM**：通过 OpenAI 兼容 API 调用（`OMBRE_API_KEY` + `OMBRE_BASE_URL` 配置）

## 启动方式

```bash
# 安装依赖
pip install -r requirements.txt

# stdio 模式（本地 Claude Desktop）
python server.py

# HTTP 模式（远程部署 / 前端 dashboard）
OMBRE_TRANSPORT=streamable-http python server.py
```

## 核心模块

| 文件 | 职责 |
|------|------|
| `outlook_store.py` | 个人 Outlook 设备码授权、串行刷新、Graph 日历/To Do、言之资源缓存和短码映射；独立 `state_dir/outlook.sqlite` |
| `gpt_work.py` / `gpt_work_store.py` | 工作附件校验、历史附件引用、独立 Codex 工作请求、工作授权、原生线程映射、profile/session 租约、事件/审批日志、幂等与保存/恢复；不重跑未知派发。同窗续聊按上次成功请求去重 MCP 目录；旧历史仅在工作代理转发时去重。详见 [工作协议](../integrations/codex_worker/README.md#协议与恢复) |
| `integrations/codex_worker/` | 固定 App Server 的独立容器、projects.mjs / projects.py 项目副本与 Git 中转、按窗口 UID 隔离、私有控制接口、原生历史与工作目录持久卷；部署边界见该目录 README |
| `gpt_subscription.py` | Gateway 的 GPT 订阅文字、公开思考摘要、多轮多图与工具续接传输：profile 隔离的 Node 私有管道、活跃 request_id 去重、取消与停止收尾、错误分类；MCP 由 Dashboard 执行 |
| `gpt_ws_workers.py` | GPT聊天与主动唤醒共用的有界WS全量worker池；可信窗口身份隔离、稳定会话标识、跨命令关联、空闲回收和取消/退出清理；配置唯一维护在ENV_VARS.md |
| `gpt_subscription_proxy.py` | Brain 的 GPT 对外入口：认证后通过既有内部地址转发至独立 Gateway，保留流式/取消语义；不持有授权或创建第二个 GPT 服务 |
| `gpt_chat_requests.py` | GPT 聊天请求的持久准入登记、同窗并发互斥与重启后防重复执行；只存摘要/状态，不存正文。GPT 用户发送重置长沉默与后台消费唤醒机会均同登记事务提交。 |
| `gpt_context_audit.py` | GPT 无正文审计的严格字段校验、请求对象指纹、执行阶段、真实 usage 与上游缓存/额度候选完成证据白名单投影；永久删除窗口时清除同 profile/session 证据 |
| `integrations/gpt_subscription/` | 固定官方 SIWC DevKit 源码及许可、AES-GCM 加密、跨进程刷新锁/轮换恢复、stdin 管理导入与本机 SSH 登录交接；Node 依赖由 package-lock 固定 |
| `claude_mcp_auth.py` | Brain 公网 MCP 的 Claude 专属密钥与内网直连校验 |
| `server.py` | **Brain** 入口（约 700KB）。MCP 工具注册（`@mcp.tool`）+ REST API（`@mcp.custom_route`）+ 记忆核心 |
| `gateway.py` | **Gateway** 入口（约 1MB）。OpenAI 兼容转发 + `/gateway` 前缀路由 + 注入/召回管线（透镜调试区分检索前排除与相关性拒绝）+ cc 持久化路由（`Route()` 注册） |
| `gateway_state.py` | 窗口状态查询按 profile 和窗口只读附带已启用 GPT 线路的最近失败类别 `gpt_wake_failure`（quota / failed），无失败则省略，不返回错误原文。Gateway/cc SQLite 状态：按引擎独立的唤醒提示词（`cc_agent_wake_prompt`、`gpt_agent_wake_prompt`，含更新时间）、带永久消息 ID 与聊天日期的会话原文、窗口闲聊/工作模式与 MCP 覆盖、固定 handoff、版本化按天滚动配置及 turn watermark、每协作者唯一主窗标记、软删除防复活、全局 Pro 额度快照、独立 `daily_reviews`、图片/文件附件、协作者归属与提示词、幂等写入、跨设备冲突、CC Pro/API 分线路 session 与 context revision 成对指针及上一检查点、显式 Haven 正文恢复的原子 lane 切换记录、Context GC 配置/历史、带 `created/recalled/breath` 原因与 context revision 生命周期的召回隔离账本；日期清单按日汇总正文、工具、附件视觉/文件正文（attachment_image_tokens 单列图片子集，不重复计入 total）、召回、thinking、运行时时间戳、消息框架和 agent wake 的 token 预估；CC 严格提交可同事务写 agent wake 结果、活动/cache 时间、next wake、silence timer 与 Bark outbox，正式主动消息（含 quiet，`delivery` 原样保存在 raw）还会在该事务内解除缓存保活的临时暂停，no-op 不解除；初始化事务约束见下方「cc 持久化（Haven 侧）」节 |
| `trpg_store.py` | 独立 `state/trpg.sqlite`；profile 隔离、phase/CAS、角色/检定/日志事务、公开与 DM 前情提要（recap）、每局设置与言之续接运行态、结束只读档案与模组软删除；`view_for` 是玩家可见性与字段白名单的唯一查询边界 |
| `trpg_dice.py` | 通用表达式掷骰、CoC 7 d100、三档难度、奖励/惩罚骰和 SAN 损失式；生产用 `secrets`，测试可注入随机源 |
| `trpg_mcp.py` | Brain HTTP 端口上的两个独立 FastMCP + 小羊 REST；独立 Bearer 鉴权，组合主/子 lifespan 启动 session manager |
| `appearance_config.py` | Dashboard 外观配置的服务端白名单 normalize，背景图 MIME/体积/尺寸校验、EXIF 方向修正与压缩；不接受客户端直接指定任意图片路径 |
| `conversation_slice_store.py` | CC 自动聊天切片的独立 SQLite 契约：在 `gateway_state.db` 中维护版本化批次、切片、任务状态、CAS 重切 revision 与独立 embedding 元数据；负责永久消息规范化 hash、source/coverage 校验、幂等创建、原子激活、source 变化失效及窗口永久删除级联。本模块不调用模型、不做召回或 Context 注入；初始化事务约束见下方「cc 持久化（Haven 侧）」节 |
| `conversation_slice_engine.py` | CC 自动聊天切片离线生成的未完成工作流：保留版本化硬约束、按 session 隔离的切片、slice-only、raw 退出入队、人工重切、最多 14 个真实聊天日的首批回填估算与显式任务执行；正式日回顾不调用本模块，后台暂不自动消费恢复队列，也不做召回或 Context 注入 |
| `agent_wake_store.py` | CC 和 GPT 主动唤醒的 Haven 持久控制面：在 `gateway_state.db` 中维护 profile/session/lane 级 schedule、总开关、分项开关、缓存保活、闹钟、沉默和随机时钟、最多 5 条 `agent_wake_alarms` 及最早闹钟镜像、版本 CAS、到期 claim、可恢复 lease 与幂等 wake run；只负责持久契约，不执行模型 turn |
| `agent_wake_scheduler.py` | CC 和 GPT 主动唤醒的 30 秒持久调度桥：领取 Haven due schedule，以独立 Bearer callback 调用 Dashboard 后台 runner，并把完成、deferred、失败与重试状态写回 wake run |
| `bark_notifications.py` | profile 级 Bark 私密配置、持久 notification outbox 与独立发送 worker；按已保存 `display_segments` 顺序推送；`delivery=quiet` 所有段 passive，loud / 缺省 / 非法值首段 active、后续 passive，支持幂等、lease、失败重试、重启恢复、deep link、正文隐藏和 AES-128-CBC 加密 |
| `prompt_store.py` | 四类产品 Prompt 覆盖持久化：按 profile 保存 `analyze`、`merge`、`daily_review`、`weekly_journey` 用户版本、revision 与更新时间；代码默认仍是系统真源 |
| `automation_store.py` | 通用自动化 SQLite 控制面：持久 schedule、逐任务执行方式和模型选择、实际 execution、run、candidate，兼容旧库重复迁移；候选 revision CAS、批准冻结、执行状态和任务 lease 与普通记忆桶隔离 |
| `automation_model_runner.py` | `daily_review` / `weekly_journey` 可用既有 API 或 Dashboard Claude Pro runner。日回顾（含手动切片共用的路由）也可选 `gpt_subscription`，通过现有 Gateway responses 接口发独立纯文本请求，使用模型默认推理力度，只接受完整结果，不带工具或聊天窗口，不自动换线 |
| `automation_scheduler.py` | 日回顾与 weekly journey 的香港时区分钟级调度规则：固定 04:00 日界线、下次运行计算、连续轨迹截止游标和可编辑时间校验 |
| `automation_executor.py` | 人工批准候选的白名单执行器；当前只注册 `weekly_journey`，负责冲突校验、批准稿 hash、派生 operation ID、重复确认回放、两步切换恢复及确认完成时原子推进轨迹游标 |
| `journey_weekly_engine.py` | 每周触发的 journey 只读输入聚合与严格三类候选生成；从已确认截止日下一天连续读取到最近完整 OB 日，积压单次最多 31 天，读取开放阶段、日回顾、新桶/独立 feel/旧桶 feel 年轮并排除旧日印象/关系天气 feel |
| `bucket_manager.py` | 桶 CRUD、搜索、评分、回收站、命中统计、分词 |
| `dehydrator.py` | 原文加元数据头的输出格式化、LLM 合并、打标与摘记；模型调用共用可热更新的 dehydration token、temperature、thinking 参数（含 `_last_merge_usage` 成本追踪） |
| `decay_engine.py` | 衰减引擎，只计算排序 score；不自动 resolved、digested 或 archive |
| `embedding_engine.py` | 向量嵌入 + 相似度搜索；可区分当前模型可用、缺失、损坏及模型/维度过期的桶向量状态；每个事件循环各用一个 API 客户端（Brain 调度线程各有循环）；记录运行态健康快照（最近成功/失败、错误类型、连续失败数） |
| `embedding_maintenance.py` | 单桶向量刷新重试（2s/10s/30s）+ 缺失/过期向量巡检：Brain 启动约 40 秒后自检一次向量接口，之后按 `embedding.sweep_interval_minutes`（默认 30）巡检、每次最多补 `sweep_limit` 张；`POST /admin/backfill` 用同一个巡检器不限量补齐。结果见 `GET /api/status` 的 `embedding` 字段 |
| `import_memory.py` | 对话历史导入引擎（含成本追踪） |
| `raw_events.py` | 隔离的原文 SQLite、显式原文检索、运行时/历史档案 scope、历史窗口目录与按时间分页读取、消息与导入幂等、私密白名单聊天档案分块归档 |
| `raw_archive_import.py` | Claude 官方与 Kelivo 导出的流式白名单适配、预览审计、跨来源疑似重复、可见聊天＋推理档案打包及确认式上传 CLI；工具和附件内容不入 Haven |
| `repair_raw_archive_thinking.py` | 历史档案正文/thinking 一次性幂等修复；默认 dry-run，只更新正文或 thinking 确有差异的消息；`--apply` 使用整批事务从 Haven 私密归档回填并重建正文哈希/FTS，异常时整批回滚 |
| `recall_policy.py` | 召回策略（none/explicit/contextual 必要性、vague 闸、相对日期、分词整词判断） |
| `reflection_engine.py` | 反思/日印象引擎 |
| `daily_review_engine.py` | 默认每日 04:30 按协作者生成第一人称日回顾；D 日材料固定为 D 日 04:00–D+1 日 04:00，安全字符预算内直接使用全部可见正文，超预算才按工作窗口压缩较早轮次并保留每窗最近原文；连续性参考仍为 D-2、D-1 两条日回顾，可由逐任务 router 选择 API、Pro 或 GPT 订阅，结果不进记忆桶 |
| `persona_engine.py` / `portrait_engine.py` | 用户画像（persona 状态 + 画像生成） |
| `memory_*.py` | 记忆分层：layers/nodes/edges/metadata/moments/diffusion/relevance/write_gate |
| `device_event_store.py` | 手机 App 原始事件 SQLite（14 天保留、event_id 去重）、纯函数会话推导与单行 digest；MCP `device_activity` 查询（「现在」一行 + 相邻同 App 碎段合并后最多 8 段明细 + 凌晨 4 点日界线的今日合计） |
| `todo_store.py` / `reminder_store.py` | 待办 / 照顾备忘持久化 |
| `room_store.py` / `darkroom.py` | 房间索引、旧条目迁移、锁、私密便条与幂等来访；复用旧 JSONL IO |
| `dream_engine.py` | 自动 dream |
| `utils.py` | 配置加载、`LLM_PRICING`、`estimate_llm_cost`、`auto_merge` |

`reflection.legacy_daily_memory_paused=true` 是旧日印象、旧自动记忆和旧每日活动汇总的硬暂停闸；它优先于运行时覆盖文件里的旧开关。旧数据与配置保留，关系整理和记忆 enrichment/backfill 仍可继续运行。新日回顾完全走 `daily_review.*` 与独立表。

### `hold` 结构化成功结果

`server.py` 的 MCP `hold` 在成功新建或合并后统一返回 `{status, action, bucket_id, bucket_name}`，其中 `action` 为 `created` 或 `merged`。会话执行器只有在 `status=success, action=created` 时才应把 `bucket_id` 记入本窗口新建桶排除账本；年轮由 `comment_bucket` 单独写入。

### feel / whisper 写入与读取

无源第一人称感受用 `hold(feel=True)` 创建不带 `whisper` 标签的独立 `type=feel` 桶；已有记忆的新感受用 `comment_bucket(kind="feel")` 写成年轮，`hold(feel=True, source_bucket=...)` 会拒绝并提示改用年轮。`whisper=True` 仅保留旧客户端兼容。`breath(domain="feel")` 排除日印象和 whisper，按 `event_time` 倒序返回（缺失时兼容回退 `date`、`created`），并同时受 `max_results`（默认 20）与 `max_tokens`（默认 10000）限制；历史 whisper 只能经 `domain="whisper"` 显式读取。

`breath(domain="pinned")` 是钉选桶专用读取入口，不受普通 `max_results` 条数限制；一次调用按 `max_tokens` 预算公平分配正文，并列出全部能够放入预算的钉选桶 ID、标题和内容。它不混入 protected、自我锚点或 journey。

### 事件时间与日期读取

`hold(date=...)` 写入 `metadata.event_time`，通常为完整 ISO 时间。`breath(date=...)` 按北京时间年月日匹配，并以 `event_time` 为事实源；只有缺少 `event_time` 时才兼容旧 `metadata.date`，两者都缺失的旧桶才回退到 `created`、`updated_at` 或 `last_active`。日期结果的排序与日期标签使用同一优先级，不能因实际建桶日期误命中事件桶。启动迁移只补缺失的 `event_time`，已有值不覆盖；补值时先取旧 `date`，再取 `created`。

### journey 隔离与读取

`domain=["journey"]` 的桶属于独立 `relationship_journey` 记忆层。普通关键词、向量、日期、词法补召、开窗浮现、写入合并候选和 bucket/moment 关联扩散均排除 journey；dashboard `/api/search` 为人工管理显式放行，但普通记忆库前端会过滤 journey，独立关系轨迹页使用专用接口读取。`breath(domain="journey")` 只返回按阶段起始时间倒序排列的精简目录（桶 ID、阶段标题、起止时间、一句摘要），选择后再用 `read_bucket(bucket_id)` 读取全文。目录优先使用结构化阶段元数据，旧桶缺失时回退到事件/创建时间与正文第一条有效行。

普通 MCP 写入口不能维护 journey：`hold(journey=True)`、`hold(domain="journey")`、`comment_bucket`、`delete_bucket_comment` 和 `trace` 对 journey 均返回拒绝；通用 Dashboard 新建入口也拒绝 journey。独立关系轨迹页通过认证的 `/api/journeys*` 读取与人工纠错，证据只维护阶段级 `journey_source_bucket_ids`；`read_bucket` 会附带证据桶名称与 ID。后台使用 `BucketManager.create_journey_stage()`、`append_open_journey_stage()` 和 `close_open_journey_stage()` 管理状态。新阶段写 `journey_status=open`，同一时间只允许一个开放阶段；关闭后写 `journey_status=closed` 与 `journey_end`。`append_open_journey_stage()` 保留兼容名称，但现在把模型给出的整合后完整正文替换进开放阶段，不再字符串追加。可传 `operation_id` 幂等去重；旧 journey 不自动迁成开放状态。

### 每周 journey 候选与人工批准

`automation_schedules`、`automation_runs`、`automation_candidates` 存在独立 `state/automations.sqlite`，不写成普通 bucket。持久调度器每 30 秒检查到期任务，并用任务 lease 防止并发重复领取；设置页可调整日回顾启停/时分与 weekly journey 启停/星期/时分/协作者，时区固定 `Asia/Hong_Kong`，日界线固定 04:00。默认日回顾每日 04:30，weekly journey 周一 05:00，后者错开半小时等待周日日回顾完成。

`weekly_journey` 的星期/时分只决定触发频率，材料范围从所选协作者的 `reviewed_through_date` 下一天 04:00 连续读取到最近已经完整结束的 OB 日；积压超过 31 天时先处理最早一段，不跳过后续日期。新桶看 `metadata.created`，独立 feel 排除 whisper 以及 `daily_impression` / `weekly_impression` / `relationship_weather`，旧桶新增 feel 年轮看 `comments[].created`，最终按 bucket ID 去重。日回顾使用当前 Haven `profile_id` 与明确协作者按日期范围读取。同一协作者已有 pending/applying/failed 候选时不再次调用模型。

候选只允许 `no_change`、`append_current`、`transition`，证据 ID 必须来自固定输入快照；`append_current` 的 draft 使用 `revised_content`，表示去重、压缩并整合旧正文后的完整开放阶段正文，默认最多 5000 字符。同一 `cycle_key + input_hash` 重试回放同一 run/candidate。编辑只替换 draft 并增加 revision，原始 preview 保留；确认请求只提交 `expected_revision + approved_payload_hash`，服务端重新规范化并冻结完整 approved payload/hash，浏览器不能临时提交另一份正文。

`automation_executor.py` 只注册 `weekly_journey`。首次确认前会校验候选仍 pending、已梳理截止游标、开放 journey 完整快照、批准稿 hash 和证据桶存在且非 journey；冲突保存结构化原因，不覆盖当前阶段。同一任务的持久 lease 串行化并发确认。`no_change` 零 journey 写入但人工确认后仍推进截止游标；`append_current` 用 `revised_content` 重写开放阶段；`transition` 以稳定的 `:close` / `:create` 派生 operation ID 两步执行。候选完成与游标推进在同一 SQLite 事务；失败、拒绝、冲突和仅生成候选均不推进。关闭成功而创建失败时保留部分结果，重试幂等回放 close 后继续 create。

## 配置

```yaml
# config.yaml 关键项（完整见 config.example.yaml）
buckets_dir: "./buckets"
merge_threshold: 75
auto_merge: true    # OMBRE_AUTO_MERGE=false 可关闭
matching:
  fuzzy_threshold: 50
  max_results: 5
scoring_weights:
  topic_relevance: 4.0
  emotion_resonance: 2.0
  time_proximity: 1.5
  importance: 1.0
  content_weight: 1.0       # 正文权重（运行时旋钮可覆盖）
  title_hit_bonus: 0.0      # 标题命中加分（运行时旋钮可覆盖）
  keyword_first_sort: false # 标题命中排最前（运行时旋钮可覆盖）
  precise_match_mode: false # 严格关键词匹配（运行时旋钮可覆盖）
  warmth_boost: 0.0         # 温暖偏置（运行时旋钮可覆盖）
```

## 环境变量

完整清单见 **ENV_VARS.md**。核心项：

```
OMBRE_API_KEY=             # LLM API key（可选；不填则脱水、打标等依赖模型的能力不可用）
OMBRE_BASE_URL=            # LLM API 地址
OMBRE_TRANSPORT=           # stdio / streamable-http
OMBRE_BUCKETS_DIR=         # 存储目录
OMBRE_AUTO_MERGE=          # true/false，关闭自动合并
OMBRE_SCORING_WARMTH_BOOST= # 温暖偏置初始值
```

## REST API

`POST /api/conversation/attachment` 的 multipart `kind=voice` 接受 WebM、MP4、Ogg Opus 或标准单声道 16 kHz PCM16 WAV，最大 4 MiB。GET 必须匹配 profile 和 session，不提供通用 prompt 视图。语音不进图片或文件附件列表；同 profile、session 的 `conversation_turns.request_id = voice-<attachment_id>` 保留原声，未发出的暂存随 24 小时清理，永久删除窗口沿用附件清理。

### Claude 公网 MCP

Brain 对 `/mcp`、`/sse`、`/messages` 及子路径逐请求校验单个 `Authorization: Bearer <key>`。无效或未配置时返回 401。密钥不放入查询参数，不签发令牌，不使用授权数据库，也不提供旧 OAuth 发现、授权或换票路由。

除 OPTIONS 预检外，仅允许来自受信内网或回环地址、Host 在直连名单内且无转发头的直连调用免密。公网名称优先排除。独立跑团和 REST 鉴权不变。接入及换钥见 [README](../README.md#mcp)。

### Dashboard 路由

**完整路由以代码为准**（`server.py` 的 `@mcp.custom_route` 90+ 条 + `gateway.py` / `trpg_mcp.py` 的 `Route()`），用 `grep -oE "@mcp\.custom_route\(\"[^\"]*\"" server.py` 实时查。下面列出 dashboard 前端实际消费的核心组：

### 跑团（Brain，独立于记忆系统）

路由由 `trpg_mcp.py` 注册，挂载在 Brain 的 `/trpg`；独立 Gateway 端口不提供这些路由。REST 只接受 `OMBRE_GATEWAY_TOKEN` Bearer，页面桌面视角固定为 `xiaoyang`，服务端 yanzhi-view 固定为 `yanzhi`，不接受 Cookie、OAuth 或 MCP token。所有局/模组/角色/日志/线索/检定查询均按启动时的 profile 隔离。

DM MCP 的 `roll_dice(expr, reason, owner=None, secret=False)` 仅在 dm 回合服务端掷骰，不改 phase 或角色卡；支持显式 `NdM`（也接受 `D`）与常数用 `+`/`-` 连接，不接受空白、括号或一元符号，至少一项骰子。整式累计 1–20 个骰子、面数 2–100、最多 6 项、常数 0–100，总和不夹底。返回及 `roll` 日志的 JSON text 为 `{type: "dice", expr, terms: [{sign: 1|-1, count, sides, rolls: [...]} 或 {sign, constant}], total, reason, owner}`；author 为 dm，secret 时 visible_to 为 dm，否则 all。玩家 MCP 不提供此工具；结束局拒绝写入。

DM MCP 的 `write_recap(public?, keeper?)` 写入独立的 `recap` 日志（至少一份非空），不改变 phase。`latest_recap(game, viewer)` 返回 `{public?: string}`，DM 另含 `{keeper?: string}`；每份各取最新一条，沿用 `view_for` 的可见性过滤。预设调查员查询只返回 pregens 字段，sheet 沿用角色卡白名单。

```text
GET  /trpg/api/modules                          # [{id,title}]，无模组正文
POST /trpg/api/modules                          # §导入 JSON；响应仅 title/scenes_count/clues_count/npcs_count
GET  /trpg/api/modules/{module}/pregens          # [{index,name,occupation,sheet}]，仅预设调查员
DELETE /trpg/api/modules/{module}               # 软删除；进行中局引用时 409
POST /trpg/api/games/{game}/end                 # 幂等结束，保留档案并清空思考/错误运行态
GET  /trpg/api/games                            # id/title/phase/module_id/ended_at/创建与更新时间
POST /trpg/api/games                            # {module_id,title?,characters?}
GET  /trpg/api/games/{game}/table?since_seq=0     # 小羊视图：phase/公开场景/同伴名与职业/自己的卡/日志/线索/自己的待掷检定
POST /trpg/api/games/{game}/action               # {text}，players → yanzhi
POST /trpg/api/games/{game}/table-talk           # {text}，不推进 phase
POST /trpg/api/games/{game}/checks/{check}/roll   # 小羊本人名下 pending 检定，服务端掷骰
POST /trpg/api/games/{game}/settle               # {expected_phase:"players"|"yanzhi"} → dm
GET/PATCH /trpg/api/games/{game}/settings        # yanzhi_model（默认 claude-opus-4-6）、persona_id（空取 dashboard 默认协作者）、context_pinned（bool，默认 true）、context_review_days（整数 0–7，默认 5）、context_main_rounds（整数 0–30，默认 10）
GET/PUT /trpg/api/games/{game}/yanzhi-runtime     # session_id/session_tokens/last_seen_seq/last_error/running_since；profile 隔离
GET  /trpg/api/games/{game}/yanzhi-view?since_seq=0 # 言之过滤视图 + public latest_recap，仅调度器
POST /trpg/api/games/{game}/yanzhi-table-talk     # {text}，author=yanzhi，不改 phase，仅调度器
POST /trpg/api/games/{game}/phase                # {expected_phase,phase}，调度器 CAS
```

局的 `ended_at` 与模组的 `deleted_at` 为可重复初始化补列的 TEXT（旧库默认 NULL）。同一 profile 仅允许一局未结束的局，MCP active_game 只定位未结束局；`_game(..., writable=True)` 在写事务内集中拒绝结束后的写入（409）。结束永久保留角色卡、日志、检定和前情提要；软删除模组不再列出/建局，档案读取仍可使用原模组，导入相同 id 可覆盖并恢复软删除模组。

每局设置存 settings_json，旧局缺字段时使用上述默认值；修改 context_* 或 persona_id 时在同一事务清空 runtime_json 的 session_id 并归零 session_tokens，模型修改不重开，已结束局拒绝修改。运行态写入可附 expected_settings（仅作事务内比较，不持久化），背景设置与原回合不一致时忽略 session_id/session_tokens，防止在途结果恢复旧会话。

`characters` 是 `{xiaoyang: 预设索引或完整角色卡, yanzhi: 预设索引或完整角色卡}`，索引从 0 开始；省略时默认选前两个预设。每个 profile 同时只允许一局未结束的局，MCP 自动绑定当前未结束局，没有可改变视角或局 ID 的玩家工具。导入格式见 README 的跑团接入说明。参数错误为 400，回合错误、重复掷骰、CAS 冲突为 409，鉴权失败为 401。

phase 合法边为 `players → yanzhi/dm`、`yanzhi → dm`、`dm → players/checks`、`checks → dm`；存在待掷检定时不能返回 players/dm，进入 checks 必须已有待掷检定。DM 发起检定立即进入 checks，可在 checks 继续追加检定；最后一项掷完自动回到 dm。暗骰在 dm 内立即完成，不改变 phase。骰子结果、原始个位/十位/SAN 前后值、扣 SAN、日志与 phase 在同一 SQLite `BEGIN IMMEDIATE` 事务提交；重复掷骰不重复扣 SAN。

`view_for(game, viewer, since_seq)` 统一过滤日志收件人、gm_note、暗骰、线索公开范围与检定归属，只返回公开场景 id/title、同伴 name/occupation 和自己的角色卡。DM 模组读取函数不注册到 REST 或玩家 MCP。模块导入响应和模组列表采用白名单；keeper JSON 从不进入玩家接口。旧版无 profile 表重建主键并归属 `default`，缺失 secret 列默认补 0，重复初始化不丢数据。

### 认证
```
POST /auth/login  { password } → set-cookie
```

### GPT 订阅授权与传输（Gateway）

模型目录（2026-12-20）：仅内部 GET models 的 `purpose=chat` 允许使用 Gateway 进程内 30 秒缓存，Brain 代理只透传此白名单提示。按服务端 profile 隔离，最多保留 64 份非空成功目录，只复用模型元数据。授权文件或密钥文件版本变化、缺失、切号、断开及异常时不复用；查询期间版本变化不写入。普通 GET models 强制刷新。模型生成与订阅鉴权保持原路径。

以下均只接受 Gateway Bearer；浏览器 Cookie 无效。profile 只取 Gateway 当前 persona 的 `profile_id`，不接受客户端指定 profile。HTTP 不提供令牌导入或读取；连接状态和模型列表均 `Cache-Control: no-store`。

**默认WS全量传输**：所有GPT聊天窗口及主动唤醒统一使用WS，无需配置profile/session名单，也无需为此关闭主动唤醒；旧名单变量不再读取。仅在明确配置HTTP手动回退时使用旧传输，配置唯一维护在[ENV_VARS](../ENV_VARS.md#GPT-订阅聊天gateway可选)。Gateway从存活准入行和未删除conversation_sessions JOIN取得session/persona/is_wake，不能用模型请求自报的身份；is_wake不再决定传输方式，同一窗口的前台与唤醒请求复用相同worker身份。外部responses契约不增加transport、session或凭据字段，Brain与浏览器的SSE保持原样。

WS 模式每窗/profile/persona 保留独立 Node worker，同一 worker 只处理一个命令；request_id/step 的现有准入之外，私有管道另以随机 command_id 绑定全部事件、audit_ack 和 cancel，旧命令事件导致连接作废。Node 复用正常 DevKit 授权/刷新锁，在请求前取得当前访问令牌；认证令牌变化会在下次发送前更换 WS，选择/断开账号关闭该 profile 的空闲 worker 并取消进行中调用。没有独立复制的 OAuth 存储。

GPT 订阅全量 WebSocket 每次握手都带 `session-id`。Gateway 根据准入记录对应的 profile、窗口和协作者生成窗口摘要，helper 结合实际认证使用的 SIWC 登录档案 ID 派生 UUIDv8。手聊、主动唤醒、工具续接和重连共用该标识。切换账号、窗口、协作者或 profile 会隔离，轮换访问令牌或重启进程不改变标识。标识仅用于握手，不进模型输入、请求正文摘要或会话记录。每条物理连接仍有独立随机 socket_id 用于诊断。跨连接命中无保证，HTTP 路线不变。握手不设置缓存 TTL，用户启用的保活由唤醒调度器执行。

最多 8 个 worker；空闲连接最多保留到 worker 创建满 55 分钟，后续请求不重置总寿命。进行中的请求不被计时器中断，结束后再回收。复用前仍检查 worker 和 WS 的 55 分钟寿命。上游可能提前断开，空闲时限不保证缓存命中。满额只能回收空闲连接，全部忙碌时拒绝。新请求可以全量建连；已发出请求无论是否已有首字，断线/超时/取消均不得自动重发或自动改 HTTP；工具和保存未知继续沿既有核对路径。正常终态前不复用，错误/异常/取消销毁 worker；停服沿既有取消/排空流程关闭活动与空闲进程。池、锁和 socket 仅进程内运行态，不建数据库连接状态表，连接池自身不发送模型请求保活。

`integrations/gpt_subscription/websocket.mjs` 只负责官方 `wss://api.openai.com/v1/responses` 的 response.create、事件校验及白名单元数据。每次完整传入现有模型输入，不带 stream/background/previous_response_id；store=false。原生工具输出仅交回 runner 一次，下一工具步骤仍发送完整输入。响应开始事件为回执，完成事件必须有匹配响应 ID、completed 状态及输出数组；缺失 usage 保持未知，不从发送字节数推算节省。

WS 的发送前证据在现有 `audit_json` 增加可选 `transport_evidence={version:1,mode:"websocket_full",wire_hash,socket_id}`，仅允许这四个字段；wire_hash 是完整 response.create 对象按原 SHA-256 排序 JSON 算法的摘要，socket_id 是不含账号/令牌的随机连接 ID。原 snapshot.body_hash 继续表示兼容旧客户端的规范模型请求对象（含 store=false/stream=true），WS 发送前仍核对它；它与剔除 stream、加上 type 的实际 WS 载荷摘要不是同一表示，不能混称。私有 request 事件把两者一起持久化，audit_ack 后才发 WS。旧 HTTP 记录和 snapshot v1 不改义、不回填，无新表列、无正文副本；真实完成 usage/cache/quota 继续沿既有白名单。WS receipt 来自响应开始事件，未提供官方请求 ID 时保持未知。

Dashboard 使用 Brain 入口时走下列转发路径，方法和正文保持 Gateway 契约：

```text
GET  /gateway/api/gpt-subscription/connection
POST /gateway/api/gpt-subscription/connection
GET  /gateway/api/gpt-subscription/connections
GET  /gateway/api/gpt-subscription/models
POST /gateway/api/gpt-subscription/responses
POST /gateway/api/gpt-subscription/cancel
POST /gateway/api/gpt-subscription/chat-requests
POST /gateway/api/gpt-subscription/work
```

Brain 先验证既有 Gateway Bearer，再从 `OMBRE_GATEWAY_ADMIN_URL` 的 `/api/config` 地址派生独立 Gateway 目标；缺少连接配置时明确返回 503，不回退到 Brain 内嵌实例，不要求 Brain 挂载 GPT 密钥。仅暴露上述路径/方法，不转发请求 Cookie、查询参数、身份覆盖头或任意上游响应头，不跟随重定向。JSON 状态/错误和 SSE 逐块透传，HTTP 断开关闭上游流，由原 Gateway 收尾取消；授权、刷新锁、活跃请求和可信 profile 仍仅由独立 Gateway 管理。没有新增环境变量、数据表或凭据位置。

```text
GET  /api/gpt-subscription/connection    # configured/status/sharing/connection_id/label/掩码 account/error；limits 固定 null
POST /api/gpt-subscription/connection    # {action:"select",connection_id} 或 {action:"disconnect"}
GET  /api/gpt-subscription/connections   # 当前 Haven profile 内的授权登记列表，不返回个人身份或令牌
GET  /api/gpt-subscription/models        # {ok,models:[{slug,displayName}]}；按账号当前目录顺序，保留 visibility=list，以及 visibility=hide 的 gpt-5.6-sol/gpt-5.6-terra；不补造目录中缺失的模型
POST /api/gpt-subscription/responses     # 文字、Astra 单段 WAV、多轮用户图片及命名空间函数续接；下述 SSE 契约
POST /api/gpt-subscription/cancel        # {request_id} → {ok,cancel_requested,request_id}
POST /api/gpt-subscription/work          # 独立工作控制，start 可带 attachment_ids，见「独立 GPT 工作运行时」
```

连接状态为 `disconnected | connecting | connected | reauth_required`；另有 `configured`、`login_method=local_ssh_import`、`usage_url`。未配置密钥时 connection GET 返回 `configured:false`，其余请求明确失败，不回退到其他付款线路。`connected` 表示已保存授权；真正使用前在锁内检查并按需刷新。状态中的 `error` 优先于状态标签：密钥/存储问题应修复原文件，不应通过重新登录覆盖。

基本请求正文含 request_id、model、input 和可选 instructions。最多 2000 个输入项，含图片的完整请求上限 64 MiB，扣除图片 data URL 后仍限 4 MiB。Gateway 按紧凑 JSON 的 UTF-8 字节数校验，两项都预留 1 KiB 用于私有管道。文字项采用 `{role:"user"|"assistant"|"developer",content:string}`。多轮 user 消息可各带一组 `[input_text, ...input_image]`，每组 1–4 张图片。审计中单条 user 消息的字节数上限同步为 16 MiB，只保存摘要。每张仅支持解码后不超过 2 MiB 的 JPEG、PNG 或 WebP base64 data URL。Dashboard 可提供含 function 的 namespace tools 和 `include:["reasoning.encrypted_content"]`。续接沿用 request_id，内部 step 为 1–4，并追加前段助手输出和按 call_id 匹配的结果，结果每项最多 8 KiB。这里仅允许受支持的工具输入项，拒绝其他附件、profile、store、conversation 和 previous_response_id。向官方固定 `POST https://api.openai.com/v1/responses` 发 `store:false,stream:true`，不继承环境中的 Platform Key、组织、项目或自定义请求头；HTTP 429 不自动重试。

`gpt-6.3-astra` 另允许每请求一条 user 消息含 `[input_text, {type:"input_audio",audio_url:"data:audio/wav;base64,…"}]`，仅接受标准 44 字节头、16 kHz 单声道 PCM16、最长两分钟。与图片一样，data URL 仅计入完整请求上限。Dashboard 的独立转写无工具、无历史；原声直发走普通聊天审计与工具续接，后续轮次不重传录音。

Dashboard 使用的 SSE 数据带同名 `type` 和客户端 `request_id`。

- `delta`：`text` 增量。
- `thinking`：仅请求 `reasoning.summary:"auto"` 时，WS 和 HTTP 只取 `response.reasoning_summary_text.delta` 的公开摘要，按项和分段以双换行分隔，作为独立的 `text` 增量。每次响应最多转发 131072 个 UTF-16 码元，超出部分舍弃，正文继续。无增量则没有此事件。摘要不写入审计，不从完成事件重放。
- `tool_continuation` 包含已完成响应中续接所需的模型输出，只传服务端内网。Dashboard 确认收到该段完成终态后才执行。审计仅记录是否有续接，原始参数、输出及推理项不写入审计。
- `completed`：仅在官方 `response.completed` 之后；可有 `responseId`、`requestId`（官方 HTTP 请求标识，与客户端 request_id 区分），`usage` 为实际数字字段 `input_tokens/output_tokens/total_tokens/cached_tokens/reasoning_tokens`，缺失为 null。它不是订阅剩余额度；`limits:null` 不代表 0 或无限。
- `completed.quotaEvidence`：本次正常 Responses 响应的被动额度证据，`{status:"observed"|"unavailable",snapshots:[]}`；只提取 `x-codex-…-primary/secondary-used-percent/window-minutes/reset-at` 和 `codex.rate_limits` 流事件，排除 API RPM/TPM。每个快照有 `source:"response_headers"|"stream_event"`、`observed_at`、`limit_id`、`scope:"unverified"`、`primary/secondary`（可为 null）；窗口字段为 `used_percent`（0–100 的有限数）、`window_minutes`、`resets_at`（Unix 秒），周期/时间缺失或无效保留 null，不推定 5h/周或恢复。头和流快照分开保留，流内同桶只留最新一条，每来源最多 16 桶，不跨观测补字段。无有效额度时为 unavailable，不等于 0%。不读取/转发原始 headers、Cookie、凭据、正文或任意事件字段，不新增模型请求；helper 和 Python stream 复用完成事件透传，Dashboard 当前忽略此字段。成功完成事件中的候选证据经 Python 字段白名单校验后，以 `quota_evidence` 写入现有 `gpt_chat_requests.audit_json`，沿用 profile/request 隔离与审计删除规则，不新增表。仅保存来源、有效观测时间、桶标识及两个窗口的数字，scope 始终为 unverified；每来源最多 16 桶，同来源同桶整条替换、不跨快照或跨请求补值。无有效候选时记录 unavailable；旧 helper 未带字段则不补记录，错误/取消不生成成功额度证据。不能假定每轮都有数字，也不能由缺失推定 0%、无限或额度恢复。该证据尚不能作为账号总额度、应用限额、模型额度或可用性判定；SIWC 真实返回及与同账号官方页的对应关系仍需验收。公开连接状态继续 `limits:null`。
- `error`：`error={code,message,retryable,status?,requestId?,param?,responseShape?,action}`。code/status/请求标识保留官方诊断，原始响应正文、令牌和可能回显的请求文字不透传。`action` 为 reconnect / usage_settings / enable_sharing / retry / inspect。

流中失败、incomplete、取消、无终态 EOF 均不能转为 completed；部分 delta 可保留，但应由窗口 2 保存为中断轮次。`subscription_sharing_usage_limit_exceeded` 提示到 usage_url 查看额度，不能推断具体重置时间；暂时不可用和普通 401/403 不清除凭据。终结性 refresh 错误才清除不可用 token 并保留登记用于重新授权。disconnect 会尝试撤销远端 renewable session；失败时仍本地断开并返回 `revocation_failed`，需到 ChatGPT Settings 检查远端撤销。

**聊天请求登记**（Dashboard runner 服务端使用）：`POST /api/gpt-subscription/chat-requests`，同样先用 Gateway Bearer 认证，profile 只取运行时可信 profile，body 的 profile_id 不生效。请求为 `{action:"claim"|"finish"|"status",session_id,request_id,owner?,fingerprint?}`；request_id 沿用传输层字符限制，session_id 最多 200 字。claim 需要 32 位 hex owner 和规范请求的 64 位 SHA-256 hex 摘要；finish 需精确 owner，status 只需窗口和请求标识。

- claim 用 gateway_state.db 的事务原子写入 `gpt_chat_requests`。同 profile/request_id 永久只准入一次；不同窗口或摘要复用返回 409 request_id_reused，同摘要重试返回 request_already_admitted。同 profile/session 同时只有一项有效 running 登记，第二项返回 conversation_busy；profile 隔离，不接受浏览器指定 profile。
- 登记保存 profile/request/session/摘要/owner/status/到期时间，以及下述无正文审计 JSON，不另存正文或授权数据。建表/索引和 audit_json 列升级可重复执行，旧行默认空串。12 分钟 lease 仅用于停止阻塞新请求：过期 running 的 status 为 interrupted，**不**授权重跑旧 request_id。Dashboard 单轮生成上限为 9 分钟并另留最终提交时间。
- finish 仅把自己的登记改为 finished，解除同窗互斥，不删除防重回执；owner 不同返回 request_owner_conflict。status 返回 `{ok,found,status}`，状态为 running / finished / interrupted 或 null。完成登记不代表正文保存成功，必须另按 request_id 核对 conversation_turns。进程死亡、网络不明及未落库草稿不能伪装成 completed。
- 这一路由不是任务队列，不执行模型、不保存聊天正文，也不提供多副本事件广播/远程停止。Dashboard 的路由、SSE、接回和失败保存契约只维护在 Dashboard reference。

**GPT 发送前上下文证据**：上述 chat-requests 另接受 `prepare` 与 `audit-list`，均在可信 profile 下运行，不开放浏览器授权代理。prepare 接 `{session_id,request_id,owner,snapshot}`，最多 512 KiB；其余操作仍限 4096 字节。仅 running 且 owner 匹配、窗口未删除时可写，首次写入后 snapshot 不可变；同内容重试幂等，不授权重新生成。`audit_json` 与准入回执位于 gateway_state.db 同一行，不另建聊天正文表，不以临时文件/进程/浏览器作事实源。

- snapshot 兼容可选 `request_settings`，存在时严格要求 `tools/reasoning/cache/other` 四个分组且每组仅有合法 `hash/bytes`。Dashboard 对实际首段模型请求逐组计算摘要：`tools` 包含原工具数组（保留顺序、名称、说明和 schema），`reasoning` 包含完整推理配置，`cache` 包含所有 `prompt_cache_` 开头字段；`other` 包含除 model/instructions/input 及上述三组外的其余请求选项，并包含最终固定的 store=false/stream=true。各组按原字段是否存在保留省略状态，再按键排序、数组原序进行 UTF-8 JSON 序列化；未发送的一组摘要对应 `{}`，不假定上游默认值。沿用现有审计行的首次写入、重开、隔离和删除规则，无新表/列或正文副本。旧客户端可省略整个字段，旧记录不回填；完整 body_hash 和最终 SDK 校验不变。必须先部署 Haven 的兼容校验，再部署发送新字段的 Dashboard。

- snapshot 严格白名单：version=1、algorithm=`sha256-json-sorted-v1`、model、body_hash、instructions 的 hash/bytes；parts 的 persona/window/background/capability/recall/current_text/current_time 仅存 hash/bytes；messages 按原序存 role/hash/bytes/source_round_id/prefix_hash；context 只接受应用估算器、余量、预算、真实模型上限 null、纳入/省略轮数及 revision。摘要是 SHA-256 小写 hex；body_hash 对最终 SDK 对象按键排序、数组原序进行 UTF-8 JSON 序列化（store=false、stream=true），不包含本地 request_id、凭据或响应头。prefix_hash 从 instructions hash 起，逐项对“上一前缀 hash + 换行 + 消息 hash”计算；不代表 token 边界。
- responses 收到已有审计记录时先校验请求对象，并拒绝已有 sending_at 的重发。Node 最终 SDK 调用前再次计算 body_hash，通过私有 `request` 事件让 Python 事务写入 sending_at；只有收到私有 audit_ack 后才发 HTTP。随后 receipt 写 acknowledged_at/安全 request ID；completed/error 写 finished_at、outcome、白名单 usage/response ID。没有回执不推断送达，缺失 token 为 null、真实零保留 0；缓存/推理是输入/输出子集。传输异常没有上游终态时保留未知，不伪造成功。旧客户端未准备证据的传输仍兼容，但不能声称存在发送前审计。
- 工具请求必须先登记。后续 `prepare-tool-step` 用原 owner 在同一审计行内为下一段登记 step 和 body_hash，上一段须成功并请求工具续接。续接绑定第一段实际使用的订阅连接，连接更换时不会把工具结果发给新账号。各段单独确认发送与终态；包含 JSON Schema 的请求以 Node 对实际 SDK 输入计算的摘要为准。
- `audit-list` 接 `{session_id,before_cursor?,request_ids?}`；每页最新 20 项，返回 records/before_cursor，request_ids 最多 20 个并返回同 profile/session 的 matched_records，用于精确关联历史页。查询不返回正文或授权数据，status/finish 不改变旧防重语义。永久删除窗口会在同一事务中清空同 profile/session 的 audit_json，保留永久防重回执；其他 profile/session 不受影响。软删除沿用原窗口隐藏与不可追加契约，不清空历史证据。

**上游缓存证据**：helper 的 `completed.cacheEvidence` 只从现有 `response.completed.response` 被动提取 `{version:1,response_model,service_tier,cache_write_tokens,diagnostics}`。`response_model` 为上游实际返回的 GPT/o 系列模型名（最多 200 字符），不是请求 model 的回填；`service_tier` 只接受 auto/default/flex/scale/priority。`cache_write_tokens` 只取 `usage.input_tokens_details.cache_write_tokens`，为 0 至 JavaScript 安全整数上限的整数；缓存读取数继续只用原 usage.cached_tokens，不从总输入推算写入。字段缺失、格式不符或未来未识别值一律 null，真实 0 保留 0。

`diagnostics` 只提取上游已返回的 `prompt_cache_diagnostics`：type 仅 cache_hit/cache_miss/comparison_response_not_found/unavailable；reason 仅在 cache_miss 时保留 model_changed/prompt_cache_key_changed/service_tier_changed/tools_changed/text_format_changed/reasoning_effort_changed/verbosity_changed/context_compacted/input_changed，其他值为 null；仅另保留非负安全整数 comparison_reusable_tokens/cache_missed_tokens。其余字段不透传。diagnostics=null 表示未取得可识别诊断，不代表命中或未命中；诊断类型不代替真实 usage 计数，也不证明上游路由。

Python 在 completed 时再次白名单过滤，存入该请求现有 `audit_json.cache_evidence`，与 snapshot 分开，沿用 profile/session 隔离、重开和删除规则，无新表/列。新 helper 缺字段时保存含 null 的结构；旧 helper/旧记录没有 cache_evidence，不补造；error/cancel 不产生完成证据。未知版本丢弃为全未知结构。无新增请求、诊断比较参数、缓存策略、授权读取、正文副本、原始 headers 或响应对象持久化。不会自动启用 comparison_response_id；SIWC 是否返回这些字段须用用户正常聊天观察。现有 Dashboard 不新增显示，本窗口可从去正文审计读取证据。

**持久化**：`buckets_dir/gpt-subscription/<sha256(profile_id)>/chatgpt-auth.json` 是 AES-256-GCM 密文（包含各登记的 client ID、已验证身份、令牌、pending refresh、导入回执）；AAD 绑定 profile，复制到另一 profile 无法解密。`chatgpt-host.json` 为此运行域稳定且非秘密的 host ID，重授权/导入不得换成本机 ID。私有目录 0700、文件 0600。密钥要求只维护在 [ENV_VARS](../ENV_VARS.md#GPT-订阅聊天gateway可选)。密钥缺失、密文损坏或身份暂时不可验证时保留原文件。旧 DevKit v1/v2 由同一锁内迁移为加密格式；初始化可重复，不改已有聊天数据库或数据表。

**刷新与导入**：只有 Haven 使用交接后的 refresh token，所有 Node 辅助进程共享同一 profile 的跨进程锁；请求取消不打断已开始的刷新。根目录 `.registrations/chatgpt-auth.json` 是另行加密的登记归属索引，导入在全局锁下先绑定 registration 到唯一 profile，禁止同一刷新登记被导入另一个 profile；归属先持久化，后续授权写入失败仍保留保守占用，同 profile 可以重试。收到带 ID token 的轮换结果先加密 fsync 成 pending checkpoint，再验证签名，后续进程可恢复验证而不重用旧 refresh token。原子 rename 后同步目录。网络响应收到至首次持久写入之间若进程/磁盘故障，仍可能需要重新授权，不能保证跨网络与文件系统的原子事务。

Node `admin.mjs` 仅从 stdin 接受 prepare-import/import。导入绑定目标 host ID 和 generation，先验证 ID token 的 issuer/audience/subject 及账号模型访问，再原子激活；校验失败不动可用授权。`transfer_id` + 摘要回执让成功交接可幂等重试，即便令牌已刷新也不会写回旧授权。新的 generation 冲突必须重新准备并登录，不能强行覆盖。本机工具在发送前保存加密的冻结记录，移除本机活动 access/refresh token；交接无回执时保留恢复记录，确认后才删除；详见[管理步骤](../integrations/gpt_subscription/README.md)。

**运行边界**：只支持每数据卷一个 Gateway worker/实例，进程内登记 `(profile_id,request_id)` 的活跃请求以去重、取消和断线清理；取消先标记再通知辅助进程，返回 cancel_requested 不是保存成功。相同 ID 在完成后可再次发起，因此长期幂等、历史保存、恢复和部署排空由窗口 2 的 runner 实现。HTTP 断开将取消这一底层传输；后台聊天若需断线后继续，runner 必须持有自己的请求，不把它直接绑定到浏览器连接。连接切换/断开先取消本 profile 活跃请求并在变更期间拒绝新请求；关闭服务会通知取消并等待刷新收尾。共享卷的多 Gateway 实例取消协调不受支持。

### 房间（Brain，服务端 Bearer）

认证只接受 `OMBRE_GATEWAY_TOKEN`（或 gateway 配置 token）的 Bearer，不接受浏览器 Cookie。

```
POST /api/rooms/visits                         # 来访按 id 幂等，冲突或房间不存在 400
GET  /api/rooms                               # 门牌、次数、总时长、最后来访；无便条
GET  /api/rooms/visits?limit=&before=          # 时间倒序，before 为 entered_at 上界；无 process
GET  /api/rooms/{id}                          # closed 只给门牌；opened 加条目和过程，永不返回便条
GET  /api/rooms/door-snapshot?session_id=&key= # 私密上下文快照，按 session_id + 当前 key 冻结；标题「【我的房间 · 今天的门牌】」，由 dashboard 滚动窗口服务端注入
GET  /api/darkroom/status                     # 兼容旧 dashboard.html，房间门口状态
```

`room` 的 read 不受锁限制，open 在北京时间 lock_until 前拒绝；none 清锁。迁移保留原 entries.jsonl，按 room_id 建 rooms.json：全部撤回的房间排除，release 对应房间为 opened，最晚未到期旧锁转房间锁。来访和门牌公开投影采用字段白名单；opened 来访里 room 工具的便条参数与带便条的回复也省略。

公开来访含 `turn_kind`（chat / agent_wake）供时间线标明唤醒；公开门牌含 `last_visit_duration_ms`，供关门页显示最近停留时长。`_build_handoff_breath` 的「言之的房间」节只放数量与 `room list` 提示，不含标题、便条或房间内容。门牌旧缓存标题升级时保留同 key 的原内容与创建时间，不重新生成。

### 桶 CRUD
```
GET    /api/buckets                          # 所有桶（含 noise 字段）
GET    /api/bucket/{bucket_id}               # 单个桶（含 noise 字段）
POST   /api/bucket                           # 新建
PATCH  /api/bucket/{bucket_id}               # 更新（支持 noise 标记），成功返回重载后的 bucket
DELETE /api/bucket/{bucket_id}               # 软删除 → 回收站
POST   /api/touch/{bucket_id}?ripple=true/false     # 轻触/激活
POST   /api/archive/{bucket_id}              # 归档
POST   /api/unarchive/{bucket_id}            # 恢复归档
POST   /api/bucket/{bucket_id}/comments      # 评论
PATCH  /api/bucket/{bucket_id}/comments/{comment_id}  # 修改单条年轮正文
DELETE /api/bucket/{bucket_id}/comments/{comment_id}  # 删除单条年轮
```

### 回收站
```
GET  /api/trash                   # 列表
POST /api/trash/empty             # 清空
POST /api/bucket/{bucket_id}/restore     # 恢复
POST /api/bucket/{bucket_id}/purge       # 彻底删除（物理 os.remove）
```

### 搜索
```
GET /api/search?q=&simulate=&include_vector=&include_noise=&include_archive=&limit=&show_all=
# simulate=true → 返回 matched_fields（title/domain/tags/content 匹配详情）
# include_vector=true → 附加 vector_similarity
# include_noise=true → 包含噪声桶
# record_stats 由后端控制（simulate 时不记录）
GET /api/search-raw   # 原文检索（GET / JSON POST）；usage_scope=runtime|historical_archive|all
GET /api/raw-conversations             # 历史档案窗口目录；只读 historical_archive
GET /api/raw-conversation-events       # 单窗口按时间正序分页；只读 historical_archive，metadata.thinking 独立于正文
```

### 相似 & 合并
```
GET  /api/bucket/{bucket_id}/similar?n=5                 # embedding 相似桶
POST /api/bucket/{bucket_id}/merge-preview?into={id}     # LLM 合并预览 + 费用估算
POST /api/bucket/{bucket_id}/merge-commit?into={id}      # 确认合并（更新 B，删除 A）
```

### 可观测性
```

### Gateway / cc 会话持久化
```
GET|PUT|DELETE /gateway/api/cc/agent-wake-prompt
GET|PUT|DELETE /gateway/api/gpt/agent-wake-prompt
GET|POST /gateway/api/cc/appearance
       # 跨设备外观配置（theme / background{kind,assetId,intensity,accentMode,accent{h,s}} / glass / font / effects）；未知字段和越界值由 Haven normalize
GET|POST|DELETE /gateway/api/cc/appearance/background
       # Bearer 私有图片读取、上传压缩后替换当前唯一图片、删除图片
POST   /gateway/api/conversation/turn
       # 兼容旧写入；携带 request_id + expected_last_round_id + persona_id 时
       # 使用原子 compare-and-append，并可同轮绑定附件、wake/silence schedule、usage/cache 与活动时间
GET|PATCH|POST /gateway/api/conversation/agent-wake
       # 读取/CAS 修改窗口 lane 的 wake_enabled、wake_mcp_enabled、keepalive_* 及各类唤醒设置，schedule 返回按 at 升序的 alarms [{alarm_id, at, reason}]；PATCH next_agent_wake_at 空值清空闹钟、非空替换为一条；POST accept_user 原子取消尚未触发的 silence timer 并返回现有 alarms
GET|POST|DELETE /gateway/api/conversation/attachment
       # 上传压缩图片、Bearer 私有读取、清除单张或当前窗口全部图片
GET    /gateway/api/conversation/turn?request_id=
       # 按 profile + request_id 读回已提交轮次及 raw_json/persona_id，供调用端持久幂等重放
GET    /gateway/api/conversation/turns?session_id=&after_round_id=&source=&chat_days=&days=1
       # 读取窗口历史；chat_days 按聊天日期读取，after_round_id 供各 CC 线路补齐未见的跨线路文字轮次；days=1 只按 profile/session 返回 [{day,turn_count}]，不读取正文
GET    /gateway/api/conversation/sessions?source=&persona_id=&deleted=1&limit=&offset=&word_stats=1
       # 默认只列活动窗口；deleted=1 只列软删除窗口；响应返回当前页 count、真实 total、offset 与各窗口 pinned_at、mode、local_engine_preference；word_stats=1 改为返回整个 profile 按 [{day,mode,turn_count,user_chars,assistant_chars}] 汇总的字数（去掉空格/换行/制表符，不含软删除窗口，不读正文出库）
GET    /gateway/api/conversation/session?session_id=&include_bucket_exclusions=1&include_context_days=1&include_rolling_seed=1&native_session_id=
       # 窗口状态、滚动配置/revision/watermark、可选日期清单（含正文/工具/附件/召回/thinking/运行时开销的按日 token 预估及未知附件数），以及按原文日和 context revision 计算的 created/recalled/breath 桶排除集合；include_rolling_seed 按当前 revision + native_session_id 精确查询本 profile/session 的 raw_json.rolling_seed 凭据，缺失返回 null，不依赖最近轮数
PATCH  /gateway/api/conversation/session
       # 修改持久窗口覆盖（含整份替换 mcp_overrides，沿用 state_version CAS）；pinned 设置每个 persona 唯一主窗；rolling_context 以 state_version CAS 生成配置版本（含钉选快照）；rolling_pinned_snapshot 以 persona + expected_context_revision 校验只补齐当前旧版本的缺失快照，不推进 revision/state_version；rolling_context.rebuild_revision=true 为一次性显式保存请求，即便配置相同也在 state_version CAS 下推进 revision，不把标记存入配置；rolling_recovery_commit 以旧 CC session ID + revision + state_version 原子切换人工正文恢复 transcript；Context GC 路径保持原契约
DELETE /gateway/api/conversation/session
       # 默认软删除并清除置顶/wake 记录，后续 turn 不得隐式复活；permanent=true 且 confirm_session_id 精确匹配时永久删除窗口数据
GET|PATCH /gateway/api/daily-reviews?persona_id=
       # 独立日回顾列表与手动微调；不进入 bucket、搜索或召回
GET|POST|PATCH /api/conversation-slices
       # Cookie 认证的切片检查、永久消息原文、额度估算、任务创建/运行/暂停/恢复/重试、人工评价与重切
```
GET  /api/hit-stats?limit=&include_zero=&order=&exclude_gated=   # 命中统计
POST /api/hit-stats/reset                                       # 重置
GET  /api/recent-searches?limit=                                # 检索追溯
GET  /api/scoring-config                                        # 读评分旋钮
POST /api/scoring-config                                        # 写旋钮（持久化 runtime_config.json）
POST /api/scoring-config/reset                                  # 重置为默认值
GET  /api/breath-debug?q=&valence=&arousal=&threshold=          # 模拟 breath（默认不记命中统计；rerank=true 时走 search 会记）
GET  /api/recall-debug                                           # 召回调试
GET  /api/status                                                 # 状态；含 embedding 健康快照与最近一次巡检结果
```

### 日记
```
GET  /api/journal                        # 列表（60s 内存缓存）
POST /api/journal                        # 新建（自动 invalidate 缓存）
GET|PATCH|DELETE /api/journal/{journal_id} # 专属详情、完整编辑与删除
POST /api/bucket/{bucket_id}/to-journal  # 桶转日记（不可逆）
```

### 关系轨迹
```
GET   /api/journeys                      # 阶段目录，兼容旧 journey 缺失字段
GET   /api/journeys/{bucket_id}          # 完整正文、阶段字段与证据桶名称/ID
PATCH /api/journeys/{bucket_id}          # 认证人工纠错；校验唯一 open 与证据桶
```

### 自动化候选
```
GET  /api/automations/status?task_type=weekly_journey|daily_review
PATCH /api/automations/schedule                    # 持久调整 weekly journey 启停/星期/时分/协作者/已梳理截止日
PATCH /api/automations/execution                   # 日回顾与周轨迹分别保存 API/Pro，日回顾还可选 gpt_subscription 与对应模型
POST /api/automations/weekly-journey/run       # 手动生成 pending 候选；不写 journey
GET  /api/automations/candidates?task_type=weekly_journey&status=pending
GET  /api/automations/candidates/{candidate_id}
PATCH /api/automations/candidates/{candidate_id}          # expected_revision + draft；保存新 revision
POST /api/automations/candidates/{candidate_id}/reject    # 只拒绝 pending 候选，零 journey 写入
POST /api/automations/candidates/{candidate_id}/confirm   # expected_revision + approved_payload_hash
```

### 导入
```
POST /api/import/upload?mode=large|small&max_chunks=N   # 启动导入
GET  /api/import/status                                 # 进度（含 cost/tokens）
GET  /api/import/results?limit=                          # 最近导入结果
POST /api/import/review                                  # 审查决策（important/pin/noise/delete）
POST /api/import/pause                                   # 暂停
GET  /api/import/patterns                                # 模式检测
```

### Outlook 日历与提醒事项

三个接口均由 `_require_room_bearer` 鉴权，无凭据返回 401；配置要求见 [ENV_VARS](../ENV_VARS.md#outlook-日历与-microsoft-to-dobrain)。

```
POST /api/outlook/auth/start          # 返回 user_code、verification_uri、expires_in、message、expires_at；重复调用复用进行中授权
GET /api/outlook/auth/status          # connected、account、pending（仅 expires_at）、last_error、calendar_id/todo_list_id 是否已缓存（bool）
POST /api/outlook/auth/disconnect     # 取消轮询，删除本地凭据、资源 ID 和短码
```

`outlook_store.py` 使用独立 SQLite（WAL、busy_timeout=5000、可重复初始化），保存 refresh/access token、到期时间、邮箱、scope、更新时间，以及「言之」日历/列表 ID 和类型隔离的短码映射。这是单个个人账号级集成，不关联聊天 session/profile。状态接口和工具不返回 token；设备码仅存进程内，重启后重新 start。每次 Graph 调用前检查凭据，到期前五分钟按需串行刷新并保存轮换的 refresh token；`invalid_grant` 清除凭据并提示重新授权。disconnect 是本地断开，不撤销微软账户端的应用同意。

MCP `calendar` 支持 list/create/update/delete；`reminders` 支持 list/create/update/complete/delete。时间输入按北京时间解释（ISO 带偏移时先转换），Graph 读写使用 China Standard Time。日历 list 默认今天零点到七天后，枚举 `/me/calendars` 并逐个读取 calendarView（`/me/calendarView` 仅默认日历），展开重复事件并跨日历排序；任务 list 可选列表和已完成项。分页完整读取，每次最多输出 50 条并报告余数，返回短码或接受完整 ID。新建只写「言之」，资源缺失或缓存 404 时重新查找/创建；每次修改会查实际归属，其他日历/列表须先征得小羊同意再传 `confirmed=true`。日历默认一小时、提前 15 分钟提醒（-1 关闭）；全天事件按零点和不包含结束日处理，默认一天，不提供重复规则。提醒事项支持 remind_at、due、notes，update 传空字符串可清除提醒/到期。Graph 429/503 按 Retry-After 重试一次，其余错误附中文步骤与原始 error.message。

[微软说明](https://support.microsoft.com/en-us/todo/using-apple-watch-with-microsoft-to-do) To Do 可通过 Outlook 账户同步到 Apple 提醒事项；自建「言之」列表在小羊当前 iOS 上的可见性、reminderDateTime 的实际提示时间和到期日仍需真机验收，MockTransport 测试不代表已完成端到端同步验证。

### 手机使用记录

仅 dashboard 服务端以 gateway bearer 调用（与房间 `_require_room_bearer` 相同），无凭据返回 401。单条事件上限 4KB、批量上限 50 条；缺少 event_id 自动生成且不去重，无时区按北京时间。

```
POST /api/device-events              # 单条/批量写入，accepted / duplicates
GET /api/device-events               # hours=24、limit=200，原始 events 与推导 sessions
GET /api/device-events/digest        # JSON digest，一行北京时间摘要；无记录为空串
```

`state_dir/device_events.sqlite` 使用 WAL、busy_timeout=5000，初始化可重复、与既有状态库隔离。写入事务顺带清理 14 天前事件；全局手机数据不关联聊天 session/profile。关闭可能漏记，同 App 重复打开前段未知、缺关闭可按别的 App 打开估算结束，超过 4 小时时长未知。

### 配置 & 记忆
```
GET  /api/config                      # 读取模型、自动打标运行参数、召回等 Dashboard 安全配置
POST /api/config                      # 热更新并可持久化模型、自动打标运行参数、召回等配置；密钥写 state/.env
GET  /api/prompts                     # 读 prompt
POST /api/prompts                     # 按 revision 持久保存产品 Prompt，下一次调用立即生效
POST /api/prompts/reset               # 删除用户覆盖并恢复当前代码默认
POST /api/prompts/test                # analyze/merge 局部草稿试跑；不改共享实例、不持久化
GET|POST /api/todos / PATCH|DELETE /api/todos/{id} / POST /api/todos/{id}/writeback   # 待办；GET count_only=1 只返回数量；删除桶 Todo 只清 todo 元数据，保留桶
GET  /api/reminders / POST /api/reminders / PATCH /api/reminders/{id}  # 照顾备忘（无 DELETE，更新 / 归档走 PATCH）
GET  /api/persona / GET /api/portrait-state*                        # 画像
GET  /api/moments / GET /api/edges / GET /api/word-map*              # 记忆图；单桶 moments 返回桶内边与带目标桶名称的跨桶边
POST /api/ingest-raw / POST /api/memories                            # 原文写入；前者兼容历史档案查重/分块归档动作
GET  /api/daily-chat-memory/pending · POST /run · POST /confirm      # 每日聊天记忆（人工审核入口已删、接口保留，见 MEM-01）
GET|PATCH /api/daily-reviews                                            # 日回顾列表 / 手动微调
POST /api/daily-reviews/run                                             # 指定日期手动生成日回顾
```

### Hooks & 调试
```
GET /breath-hook                      # SessionStart hook（自动 breath）
GET /dream-hook                       # /introspection-hook 的旧兼容路径（清醒自省），不是夜梦生成
GET /introspection-hook               # 自省 hook
GET /api/debug/injections             # 注入调试；含检索前排除桶及 recalled/created/breath 原因与日期（见 README「Gateway 注入边界」）
```

---

## 关键实现细节

### 重构召回正式决策

`recall_policy.py` 的 `RecallNecessityPlan` 在候选相关性之前判断 `none / explicit / contextual`，并用 `targetable` 防止无目标明确请求扩大检索。`gateway.py` 先组合关键词、语义、精确锚点、关系轴与 planner 补充结果形成有界中性候选池，再由统一 relevance 和代码版 `promote / neutral / reject` utility 产生正式桶结果，最多一张卡；旧 admission、旧选卡与 legacy 切换已退出运行路径。排序使用 `score_without_freshness`，保留重要度、相关性和 session 防重复但不使用长期记忆 freshness。普通 keyword-only 或纯标题命中不能靠分数下限证明相关。语义查询默认超时为 5 秒；在 `query_timeout/query_failed/query_embedding_unavailable/query_embedding_failed` 时，`explicit` 要求可信主题同时命中标题与正文且 keyword >= 0.65，`contextual` 要求可信主题命中正文且 keyword >= 0.83；`disabled_for_request` 不属于故障降级。`recall_shadow_debug` 是兼容保留的字段名，记录统一审核的 `candidate_origin / retrieval_score / rebuilt_score / rebuilt_freshness_ignored`、`effective_bucket_ids`、`eligible_unselected_candidates` 与拒绝候选，不再比较 legacy/rebuilt。旧 source-record 后置追加不得绕过 Utility 或单卡上限。Dashboard session 的 `injected_buckets ∪ session_created_buckets` 排除集合会先从 Hook 候选池移除，并在输出前再次硬过滤；排除桶不能返回，也不能抢占单卡位。Hook 卡片正文后只可附一行最多两个显式关系边的桶名与 ID，不附关联正文。

普通召回一旦可靠命中桶，输出正文后会按 `read_bucket` 的标签格式附带该桶年轮；年轮仍不能独立成为召回 seed。大桶进入局部窗口模式时优先保留受 token 预算约束的年轮文本，再压缩正文窗口。

### 桶存储与激活边界

`bucket_manager.py` 将长期记忆保存为 Markdown + YAML frontmatter，embedding 派生索引独立存于 `buckets_dir/embeddings.db`，可重新生成。Journal 是独立目录与读取通道，不进入普通 `list_all()` / `search()`。

新桶 `activation_count=0`；普通 `update()` 编辑正文或元数据不自动刷新 `last_active` 或激活次数。`touch()` 更新激活时间并增加次数，`mark_surfaced()` 仅记录 `last_breath_surfaced`，不影响衰减计时。`resolved=True` 不自动搬入 archive；生命周期变更须显式操作。

### 衰减分与生命周期

`decay_engine.calculate_score()` 使用浮点激活次数（至少按 1 计），短期（距激活不超过 3 天）时间/情感权重为 0.7/0.3，长期对调。`resolved` 降权为 0.05，兼有 `digested` 时为 0.02；未解决且 arousal > 0.7 时乘 1.5。pinned/protected/permanent 返回 999，feel 返回 50。后台周期只计算分数和统计，不自动结案、消化或归档；此分数也不替代 Gateway 的统一召回决策。

### 输出格式化与摘记失败边界

`Dehydrator.dehydrate()` 直接返回元数据头与原文，不调用 LLM 压缩。不能把旧规格的“所有公开方法均要求 API”应用到此方法。模型打标、合并、长内容摘记仍走各自模型调用；失败是否回退由调用入口决定。`grow()` 非直接结构化内容的短输入（少于 30 字）跳过 digest，analyze 失败用默认打标；长输入 digest 失败返回错误，成功拆分后的单条写入异常隔离，不阻止其他条目。

### 自省与显式关联

`introspection()` 支持创建日期过滤和分页（limit 1–30），排除 permanent/feel/journey、resolved/digested、pinned/protected 与最近 10 分钟 breath 已浮现的桶。`dream()` 仅兼容转发到 `introspection()`，不是另一套固定开窗流程。

frontmatter 的 `related` 是手工关联字段，`state/memory_edges.jsonl` 是显式关系边，两者不等同；关系边参与召回时仍受统一审核与单卡上限约束，见「重构召回正式决策」。

### 噪声系统
噪声 = `resolved=true AND importance=1`。标记时写入 `importance_before_noise` 备份；撤销时自动恢复。`search()` 默认排除，`include_noise=true` 可包含。各 API 响应含 `"noise": bool` 字段。

### 回收站
软删除流程：`delete()` → 写 `original_type` + `trashed_at` → `shutil.move` 到 `buckets/trash/`。`_find_bucket_file()` 搜索 trash 目录。恢复/彻底删除/清空均通过独立方法。

### 命中统计
`buckets/hit_stats.json` 持久化。`search()` 调用 `record_hit()` 记录（debounce 10 次或强制刷新）。`api_breath_debug` 有 query 时也记录。`record_surface_trace()` 记录 breath 无查询浮现。

### 检索评分旋钮
`runtime_config.json["scoring"]` 持久化，启动时加载。全部默认值 = 跟上游行为一致。通过 `apply_runtime_scoring_overrides()` 即时生效。

### 产品 Prompt 持久化与硬约束
`state/prompt_overrides.sqlite` 只保存用户自定义产品层，不复制代码默认；不存在覆盖时始终读取当前版本的系统默认。表按 `profile_id + name` 隔离，初始化和旧表补列可重复执行，保存使用 revision 检查跨窗口冲突。四个白名单名称为 `analyze`、`merge`、`daily_review`、`weekly_journey`。

生成时按“协作者基础提示词/默认模块 + 可配置产品层 + 服务端硬约束 + 固定材料”组装。自动打标的 JSON/字段/domain/保留标签、记忆合并的 section/身份/正文约束、日回顾的材料与独立表边界、weekly journey 的 JSON/三类候选/固定证据/实质变化/不得编造/零自动写入/revision-hash 均不可由自定义正文替换。`GET /api/prompts` 同时返回运行时叠加说明、实际模型硬约束全文和模型返回后的服务端校验摘要，供 dashboard 只读展示完整分层。自动打标与记忆合并共用 dehydration 的 `max_tokens`、`temperature`、`thinking_mode`，经 `/api/config` 热更新并写入 runtime overlay；`analyze` 和 `merge` 的测试通过局部 Prompt 参数试跑，不再临时改写全局 `Dehydrator` 属性。日回顾与 weekly journey 不提供会污染正式表或候选的测试入口。

### 中文分词
`jieba` 分词（`_split_query_tokens()`），自动切长句。内置 stopword 过滤。`precise_match_mode` 开启时从 `partial_ratio` 切换到精确子串匹配。

### 双重打分模式
- **默认**（`precise_match_mode=false`）：四维加权（topic + emotion + time + importance）+ 温暖偏置 + 标题加分
- **精确模式**（`precise_match_mode=true`）：纯关键词 token 命中计数，砍掉 emotion/time/importance

### 关键词命中优先
当 query 的 token 精确匹配了桶的 name 或 domain 时，即使综合分未过 `fuzzy_threshold` 也强制通过（normalized 设为 threshold × 0.7）。

### hold 不自动合并
`_merge_or_create()` 始终新建桶（2026-10-04 移除了从未触发的自动合并分支：三个调用方都传 `allow_merge=False`，且写回语句在 return 之后不可达）。`OMBRE_AUTO_MERGE` 与 `merge_threshold` 已不影响 hold；导入流程的合并另由 `import.auto_merge_enabled` 控制。

### Journal 缓存
`_JOURNAL_CACHE` 60s TTL。新建、编辑、删除日记时均 `_invalidate_cache("JOURNAL")`。Journal 使用独立目录和专属 GET/PATCH/DELETE；标题、正文、作者、`event_time`、锁定状态可编辑，`created` 不随编辑改变。

### LLM 成本追踪
`utils.estimate_llm_cost()` 支持 18 个模型。导入和合并预览返回 cost/cny/token 用量。

### 相似记忆
依赖 embedding 引擎（`config.yaml` 中 `embedding.enabled`）。返回 `{items, embedding_enabled, total_scanned}`。

### cc 持久化（Haven 侧）

工作附件按窗口校验后随正式轮次绑定，raw.gpt_attachment_ids 保留发送顺序。GPT 工作窗口的请求互斥、原生线程映射、审批与保存恢复见[独立 GPT 工作运行时](#独立-gpt-工作运行时)。

GPT 主动唤醒在 `gateway_state.db` 的 `agent_wake_schedules` 中用 `gpt_subscription` 线路按 profile 和窗口保存。复用原有闹钟、对话沉默检查、Followup、时间策略及通知事务。前台受理新用户发送时清除上一轮对话沉默和 Followup，成功保存可采样新的对话沉默。开关默认关闭，两档小时数默认 2 与 6。当天的两个随机时间与已使用状态按北京时间持久化。受理新用户发送时取消旧长沉默计时，只有与该请求匹配的 GPT 前台回复成功完成且保存后才建立新锚点。旧记录从下一轮成功回复起算。随机机会在同日冲突时重试，过日丢弃。Haven 将 GPT 请求登记与机会消费放在同一事务，避免进程重启后重复发模型请求。保存唤醒轮次时检查登记仍有效，并在同一事务提交唤醒完成和通知 outbox。

GPT 额度候选证据复用请求审计持久化，字段及未知值边界以本文件 `completed.quotaEvidence` 条目为准，不复用 Claude Pro 额度快照。

手机原始使用事件独立存于 `state_dir/device_events.sqlite`，与聊天库、profile/session 隔离；属于家庭全局设备数据。详见上方「手机使用记录」。
cc 配置/用户数据由 **Gateway** 持久化到 Haven 数据库，路由注册在 `gateway.py`（~21441 行 `Route()` 列表）：
```
/api/cc/personas      # 协作者（含 dirs/write_dirs 与 selfhost_defaults；密钥硬拦）
/api/cc/agent-wake-prompt # CC 唤醒提示词
/api/gpt/agent-wake-prompt # GPT 唤醒提示词
/api/cc/appearance    # 跨设备外观 JSON（cc_appearance_config 表）
/api/cc/appearance/background  # 当前单张背景图（cc_appearance_background 表）
/api/cc/upstream      # 上游模型配置（cc_upstream_config 表）
/api/cc/permissions   # 写权限批准
/api/cc/mcp           # MCP 工具配置
/api/cc/pro-usage-snapshot  # 当前 profile 最近一次 Pro 额度快照；GET / POST 单条覆盖
/api/notifications/bark     # Bark 掩码配置、最近状态与测试推送；GET / PATCH / POST
```
这些 Gateway 路由要求服务端 Bearer；Dashboard 代理路径见 dashboard `docs/reference.md`「文件结构速查」的 `app/api` 行。

窗口 MCP 覆盖存 `conversation_sessions.mcp_overrides TEXT NOT NULL DEFAULT '{}'`，旧库幂等补列，损坏 JSON 读取为空对象。现有 Bearer `/api/conversation/session` GET/PATCH payload 包含 `mcp_overrides`；PATCH 整份替换，仅接受最多 64 项 `^[A-Za-z0-9_-]{1,64}$` key 与布尔值，沿用 profile/persona 隔离和 `expected_state_version` CAS，不更改其他字段。全局默认值由 dashboard 存在既有 `cc_mcp_config` JSON 的 `servers[].defaultInWindows` / `builtInDefaults`（缺省 true），不另建配置表。

唤醒提示词的 `instructions`、`tool_description`、`updated_at` 按引擎分别存 `gateway_state.db` 的 `cc_agent_wake_prompt` 和 `gpt_agent_wake_prompt` 单行表，旧 CC 配置保留，GPT 不复制或覆盖 CC；GET 无自定义时返回 `config: null`，PUT 覆盖，DELETE 删除该行以恢复 Dashboard 默认文本；使用相同 cc Bearer 鉴权，旧库建表可重复执行。

外观配置与当前单张背景图存 `gateway_state.db`，不是 Dashboard 本地文件。配置接受 `apricot`（默认）、`sakura`、`mist`、`dusk`、`pearl`、`canopy`、`rain`、`silver` 八主题；旧 `linen` 归一化为 `apricot`。背景接受 gradient/upload/none，另有玻璃参数、标题字体与字号、雨痕模式与强度；upload 只能引用库中当前 asset ID。`font` 保留整体 `scale`（0.85–1.3），并有独立的 `titleScale`、`bodyScale`、`metaScale`（各 0.85–1.4，默认 1）；旧配置缺少三项时自动补默认值。上传限 JPEG/PNG/WebP、5 MB 与 3000 万像素，服务端修正 EXIF 方向并压到最长边 1920px 的 JPEG。删除图片时上传背景配置回到 gradient；旧库建表迁移可重复执行。

GPT 会话选择扩展为 `local_engine_preference="gpt_subscription"`，模型存在新增的 `conversation_sessions.gpt_subscription_overrides_json`（对外为 `{model}`，空对象恢复未选模型）。启动迁移兼容旧库且可重复，缺省 `{}`；只允许 model 字符串（最多 200 字），未知字段拒绝；沿用 profile/session/persona 隔离及 state_version CAS，局部保存不覆盖 CC/selfhost 字段。GPT 轮次的 source 为 `gpt_subscription`，正文、请求幂等、round/message ID、召回排除账本及日回顾输入仍复用下述表；raw_json 记录实际模型、请求摘要、context revision、usage 或 null 及 completed/cancelled/failed，不写 Claude 原生 transcript。GPT 准入回执见上方 Gateway 契约，不把它当历史表。

会话轮次存 `conversation_turns`，每轮同时分配稳定的 `user_message_id` / `assistant_message_id`，并按窗口时区与日界线保存 `chat_day`；旧行启动迁移时确定性回填。窗口状态存 `conversation_sessions`，其中 `pinned_at` 为每个 persona 至多一个的手动主窗标记；软删除会清除此标记和同 profile/session 的 wake 记录，严格写入拒绝向已删除窗口追加 turn，防止后台任务使窗口复活。滚动配置版本存 `conversation_context_versions`，只保存配置与保存时的 turn watermark，不为每次请求复制整份上下文。当前 revision 的每日实际处理仍以已持久化轮次 raw_json.rolling_seed.days 为事实源，精确查询接口不另存副本、不受最近 50 轮限制；同 revision 冷恢复不因此重建。图片/文件元数据与文件解析正文存 `conversation_attachments`；图片同时保存宽高与 Anthropic 视觉 token 估算，旧图片只要私有源文件尚未清除，日期统计即可从文件头补算；每日 token_estimate.attachment_image_tokens 是 attachments 中图片的子集，文件正文不计入该子集、total 不重复累加；清除后沿用已有 estimated_tokens，只有未清除且估算为 0 的图片才尝试读源文件补算；私有文件位于 `buckets_dir/cc-attachments`。图片上传可带 `origin=assistant`（言之用 dashboard `send_image` 发的图，不挂 turn），这类附件不参与「未挂 turn 超过 24 小时」的暂存清理；手动清除照常生效。`conversation_turns.turn_kind` 兼容区分 `user` / `agent_wake`，旧行默认 `user`；wake 可保存空 assistant 正文，并在 `raw_json` 记录 wake event（含渠道无关的 `agent_wake.delivery`：loud / quiet；旧记录缺省视为 loud，noop 不写）、wake_ops（旧 next_wake 历史仍可读）、usage 与版本化 `display_segments`。主动唤醒控制面与会话表共用 `gateway_state.db`：`agent_wake_schedules` 按 `profile_id + session_id + lane_id` 隔离 cache/agent/silence 三类时钟、窗口 Bark 开关、CAS 版本和 lease，`agent_wake_alarms` 以 `(profile_id, session_id, lane_id, alarm_id)` 为主键保存 `at / reason / source_turn_id / created_at`，`at` 建索引，启动把旧非空单值迁移为一条 `w_` + 6 位随机 ID 的闹钟（scope 已有闹钟则跳过）；所有闹钟修改后重算 `next_agent_wake_at / wake_reason` 最早镜像及原 due_at。本轮 `wake_ops` 按调用顺序与轮次同事务应用，失败回滚；schedule 在开关关闭时忽略，cancel 带 ID 只删该条（不存在忽略），无 ID 清空闹钟和 followup，followup 保持单条最后一次生效；最终超过 5 条保留最早 5 条，旧 `wake_decision` 兼容一版。`agent_wake_runs` 以 `wake_id` 保存幂等运行状态，并快照 `fired_alarm_ids`、按时间顺序「；」拼接的 `reason` 及 `pending_alarms`；升级前尚未完成的旧 agent_schedule run 也在新增列的首次迁移中补齐已响 ID / 原因 / 剩余闹钟快照；recovered run 沿用快照，scheduler 只改变 callback 数据来源，claim/lease/CAS/调度策略不变。wake 成功提交只删该 run 已响 ID，失败/deferred 不删；兼容无 run 的旧 caller 时只消耗与 wake_at 相等的闹钟；窗口软删除或永久删除时清理同 profile/session 的 wake 记录。`bark_profile_configs` 按 profile 保存 server URL、device key、加密 key 和分段策略，读取只返回掩码；`notification_outbox` 在可见 agent wake turn 的同一事务内按 `profile_id + turn_id + segment_index + splitter_version` 幂等创建，入队从 wake update 读取 `delivery`，仅接受 loud / quiet，其余按 loud；quiet 所有分段 passive，loud 首段 active、后续 passive，profile 与窗口通知开关仍生效，noop 和前台回复不入队。quiet 属于正式可见主动消息，缓存保活与 followup 契约沿用响档。独立 worker 顺序发送、失败重试并在重启后恢复。

自动聊天切片同样使用 `gateway_state.db`，但不进入任何 bucket 表：`conversation_slice_batches` 保存包含合法 0 切片结果的不可变版本批次，`conversation_slices` 保存同一 session/chat day 内连续且不重叠的永久 message ID 范围，`conversation_slice_tasks` 保存任务幂等状态、消息/token/调用预估和运行时间，`conversation_slice_revisions` 用 `BEGIN IMMEDIATE` + expected revision 分配人工重切序号，`conversation_slice_embeddings` 只预留独立 slice embedding 元数据。source hash 使用固定顺序 JSON，仅包含永久 message ID、角色、最终可见正文及已绑定附件 ID/SHA-256；不含 thinking、工具日志、重试或更新时间。批次完整校验后才在单事务替换上一 active；失败保持旧 active。source hash 改变会令旧切片 `source_changed` 并退出 active 读取；排队后 source 改变的任务不会调用模型，会失败并为新快照创建恢复任务。窗口软删除只动态停止切片资格，数据保留；永久删除在同一 profile/session 事务内清理批次、切片、任务、revision 和 embedding。

`PATCH /api/automations/execution` 的 daily_review 增加 gpt_subscription，model 必填，沿用 automation_schedules 的 execution_engine / execution_model。weekly_journey 仍仅支持 api / pro。正式日回顾的定时与手动入口直接调用 `DailyReviewEngine.generate()`，不经过切片联合 JSON。`ConversationSliceEngine.generate_daily_bundle()` 作为未完成能力保留，但不接入正式日界任务；从原文态退出仍只排 `raw_exit`，切片失败仍可排 `slice_recovery`，后台暂不自动消费这两类队列，只有 `/api/conversation-slices` 的人工任务控制会显式运行。历史任务先返回消息数、估算输入 token、预计调用次数及签名，确认签名后只创建 queued 任务，首批最多 14 个真实聊天日。当前仍没有切片关键词/向量召回、召回透镜线路或正式 Context 注入。

CC 与 GPT 按 profile、窗口和线路持久化唤醒配置。总开关 `wake_enabled` 默认开，关闭时清空 `due_at` 并使旧领取失效，保留分项设置和闹钟。恢复时按当前各时钟排期，过期闹钟可立即触发。`wake_mcp_enabled` 默认 CC 开、GPT 关。两端的 `long_silence_enabled` 和 `random_wake_enabled` 都默认关。长沉默以标记 `arm_long_silence` 的成功前台回复为锚点，两个时长支持正小数小时。随机每天北京时间抽两次，CC 成功保存消费机会，GPT 在请求登记时消费。

保活 `keepalive_enabled` 默认关。开启后按成功请求的 `cache_refresh_at` 加 `keepalive_minutes`（1–1440，CC 默认 55，GPT 默认 40）计算 `cache_keepalive_deadline`。其他唤醒同时到期时优先执行其他唤醒，保活等待下一次成功刷新。保活走正常后台模型请求，受全局后台轮次限制。按北京时间自然日、每条线路单独计 `keepalive_count`，CC 开始执行或 GPT 登记准入时计一次。`keepalive_daily_limit` 为 1–144，默认 36，达到后顺延至次日。`keepalive_sleep_enabled` 默认关，开启后跳过 `keepalive_sleep_start` 至 `keepalive_sleep_end`（北京时间 HH:mm，默认 03:00–09:00，可跨日，左闭右开）。用户闲置 `keepalive_idle_hours`（1–168，默认 24）后仅暂停保活。旧 GPT 心跳首次迁移沿用开关、间隔下限、当日次数、每日上限（最多 144）及睡眠时段，停用旧独立计时器，缺少刷新时间时等待新请求。

Haven Brain 每 30 秒按持久 `due_at` 领取 wake 任务；成功用户/wake turn 在 Haven 单事务提交消息、活动/cache 时间、turn-local wake 决定和 silence timer。版本、lease 与失败退避由持久状态约束；Dashboard 的协调器、SDK iterator 与恢复流程见 dashboard `docs/reference.md`「cc 数据持久化契约」。

其余会话持久化契约：

- 订阅、API 中转站和 selfhost 共用的协作者基础提示词存 `cc_personas.base_prompt`，默认值为原 cc 闲聊模式提示词；短暂使用过的旧 selfhost 三句默认文案在读取时迁成该统一默认。提示词模块存 `cc_personas.prompt_modules`，每条包含 id、名称、正文和默认启停，Dashboard 的提示词组装见 dashboard `docs/reference.md`「cc 数据持久化契约」。旧 `prompt` 在读取时兼容成一个默认开启模块。当前窗口的差异化启停存 `conversation_sessions.prompt_module_overrides_json`，未覆盖的模块继续跟随协作者默认。
- 空正文提示词模块可保存在 `cc_personas.prompt_modules`；Dashboard 的编辑与组装行为见 dashboard `docs/reference.md`「cc 数据持久化契约」。
- 一个 `session_id` 永久绑定一个 `persona_id`；旧窗口从首轮 `client="ob2-chat/<persona>"` 回填，无主历史归 `ombre`。
- `conversation_sessions.recall_mode` 保存单窗口召回覆盖：`''` 跟随窗口模式（CHAT 开、WORK 关），`on` 强制开，`off` 强制关。旧库补列默认 `''`，状态 PATCH 使用版本冲突检查并按 profile/session 隔离；它不存入会在追加 turn 时重建的 `cc_overrides_json`。
- `local_engine_preference` 保存用户首选；Dashboard 的有效引擎选择见 dashboard `docs/reference.md`「cc 数据持久化契约」。
- `handoff_snapshot_json` 按 `profile_id + session_id` 保存 Dashboard 已完成统一预算裁剪的换窗正文与统计；只接受首次写入，后续轮次和幂等重试不得覆盖。调用端的选择、预算裁剪与注入规则见 dashboard `docs/reference.md`「cc 数据持久化契约」。
- `GatewayStateStore` 初始化先用 `BEGIN IMMEDIATE` 取得写事务，再执行幂等迁移；成功提交、异常回滚，所有出口都关闭连接，避免并发初始化读锁升级冲突及失败后的锁泄漏。Brain 自动任务定时器复用启动时已初始化的 `gateway_state_store`，不重复迁移。
- `frozen_persona_append` 按 `profile_id + session_id` 首次写入后冻结，保存 CC 实际系统提示词追加前缀；Dashboard 重部署或换设备后继续读取原值，窗口永久删除时随 `conversation_sessions` 一起删除。`frozen_persona_append_initialized` 区分“尚未写入”和“已冻结为空串”，旧库迁移可重复执行。
- `cc_pro_usage_snapshot` 每个 profile 只保留最近一条 Claude Pro 额度快照，新读取覆盖旧值，不按窗口累积；Dashboard 的展示规则见 dashboard `docs/reference.md`「cc 数据持久化契约」。
- 严格写入用 `request_id` 防重复，用 `expected_last_round_id` 拒绝基于旧历史的跨设备追加；SQLite `BEGIN IMMEDIATE` 内统一分配下一轮。
- 正常用户 turn 成功写入时在同一事务按窗口配置只采样一次 `conversation_silence_check_at`，并绑定 `silence_source_turn_id` / `silence_policy_version`；幂等重放不重采样。下一条用户消息进入模型前通过独立原子操作取消仍在未来的 timer。Wake turn 不更新 `last_user_activity_at`，只更新 heartbeat/model 活动；CC 以已确认缓存读写的请求开始时间刷新保活，GPT 以调用端提供的成功请求时间刷新，含后台 no-op。
- GPT 历史和按请求查回时，若 `raw_json.gpt_attachment_ids` 与本轮所绑定的附件 ID 完全一致，则按该顺序返回，否则沿用原顺序。附件先按窗口暂存，严格写入把有序 ID + SHA-256 纳入幂等指纹并在同一事务绑定轮次；图片接受 JPEG/PNG/WebP（压缩后单张不超过 2MB），上传时从文件头保存宽高并按 Anthropic 视觉缩放规则估算 token；文件接受 PDF/DOCX/MD/TXT/CSV（单个不超过 4MB，并保存浏览器提取的受限正文及其完整注入包装估算），每轮两类合计不超过 4 个。私有读取必须经 Bearer 网关，未绑定附件 24 小时后在后续上传时清理；按 `kind=image/file` 分类清除互不影响，文件清除同时擦除解析正文，但已保存 token 估算保留供历史统计。
- `/api/conversation/turn?request_id=` 可在进程重启或换设备后读回严格写入结果；调用端的校验与结果重放见 dashboard `docs/reference.md`「cc 数据持久化契约」。
- `cc_overrides_json` 保存当前 CC Pro/API 路由及各自模型、力度、thinking 和 API provider 选择；`cc_lanes_json` 按 `subscription` / `api:<provider_id>` 分别保存 Claude 原生 `cc_session_id`、同一恢复指针的 `context_revision` 与 `seen_round_id`。新 CC 会话编号只能和它对应的 revision 成对更新；本轮未取得编号时只推进游标，不得让新 revision 继续指向旧 transcript。编号真实切换时同时保留 `previous_cc_session_id` / `previous_context_revision` / `previous_seen_round_id` 作为上一已知检查点。`rolling_recovery_commit` 以旧 ID、当前 revision 和 `state_version` 三重 CAS 提交人工恢复指针；Dashboard 的 transcript 写入前置条件见 dashboard `docs/reference.md`「cc 数据持久化契约」。成功后在 lane 写入 `last_body_recovery` 计数，不修改或复制 `conversation_turns`。只有该线路的 CC 轮次严格写入成功才推进自身游标；旧 `cc_seen_round_id` 仅保留兼容。
- `rolling_context_json` 保存固定窗口/按天滚动策略、时区、日界小时、逐日 `raw/review/omit` 三态，以及钉选桶、日记、最近普通桶、feel、随机高重要度桶的已选 ID；钉选桶另存 `pinned_snapshot`（ID、标题、正文、顺序，空数组有效），桶修改/取消钉选/删除不刷新已保存快照；相同选择但快照变化也递增 revision。Dashboard 的快照捕获、背景层读取与各引擎注入见 dashboard `docs/reference.md`「cc 数据持久化契约」。旧 revision 缺快照时首次模型请求先通过 `rolling_pinned_snapshot` 原子补齐 session 和当前 context_versions JSON：按 profile/session/persona + expected_context_revision 校验、拒绝软删除窗口、首次写入胜出，revision/state_version 不变；这是一次性版本补齐，其后快照冻结。审计仅预览不补齐。旧客户端真实修改配置但不提供快照时使快照失效，在下一请求重新初始化；新客户端保存时提供完整新快照，无数据库新列。每次真实修改递增 `context_revision`，记录当时 `context_turn_watermark`，并以 `previous_strategy`、`previous_day_modes` 标明紧邻上一 revision 的策略和日期模式。首次 fixed→rolling 可同时保存 `allow_fixed_body_restore`。CC lane 写入同轮 revision；Dashboard 的 transcript 迁移与正文恢复规则见 dashboard `docs/reference.md`「cc 数据持久化契约」。滚动模式的桶排除集合同步当前 Context：`created` / `breath` 覆盖所有当前 raw 日，`recalled` 覆盖最新 raw 日与当前 revision 重建后的注入；旧召回被剥离或日期退出 raw 后，若无其他原因则允许再次召回。
- `context_gc_json` 按窗口保存默认关闭的 05:30 自动开关、始终保留 key、最近 20 次释放估算和旧/新 Claude session 指针。减负只更新 `cc_lanes_json` 指针与 GC 日志，不复制或改写 `conversation_turns`；提交必须同时命中 `state_version` 和旧 `cc_session_id`，否则冲突失败。
- 兼容冷却的已召回桶继续落 `injected_buckets`，本窗口写入桶继续落 `session_created_buckets`；新的 `conversation_bucket_exclusions` 在同事务记录 `created/recalled/breath`、round、context revision 和观测时间，作为滚动 Context 隔离原因的事实源。`gateway_schema_migrations` 保证升级时只扫描一次历史 `raw_json.tools`，回填旧 `hold/breath` 结果中可识别的 bucket ID。召回冷却读取 `injected_at` 时把旧无时区值与新 UTC-aware 值统一按 UTC 计算，避免混合时间格式导致 hook recall 500。
- 永久删除会先删除该窗口附件文件，再清理带 `profile_id` 的窗口数据，不删除长期记忆桶；旧的无 profile 诊断/冷却表暂不清理。

---

## 调试 / 常用命令

`$HAVEN_URL` 填 Haven 在 Coolify 上的公网地址。

```bash
# 重置命中统计
curl -X POST $HAVEN_URL/api/hit-stats/reset \
  -H "Cookie: $(curl -s -X POST $HAVEN_URL/auth/login \
    -H 'Content-Type: application/json' \
    -d '{"password":"<OMBRE_SESSION>"}' -i | grep set-cookie | cut -d';' -f1 | cut -d' ' -f2)"

# 测试搜索（含匹配详情）
curl "$HAVEN_URL/api/search?q=今天&simulate=true" \
  -H "Cookie: ..."

# 重置评分旋钮为默认值
curl -X POST $HAVEN_URL/api/scoring-config/reset

# 查看配置
curl $HAVEN_URL/api/config

# 实时查全量路由
grep -oE "@mcp\.custom_route\(\"[^\"]*\"" server.py
```

---

### GPT 模型能力与力度

订阅模型目录只透传有效的正整数 `context_window/max_output_tokens` 为 `contextWindow/maxOutputTokens`，以及上游声明的支持力度/默认力度；缺失不推断或补固定容量。会话 `gpt_subscription_overrides` 接受独立的 `model/effort`，继续使用现有按 profile/session 隔离的 JSON 持久层，不新增表结构。`reasoning` 请求允许有效的 `effort` 和/或 `summary:"auto"` 并原样纳入真实请求与审计 body hash。审计兼容旧 null 模型容量和新目录容量，应用预算允许未知 null。

### 独立 GPT 工作运行时

start 允许仅附件或图文混发，最多四个不同的同 profile、同窗口、尚未绑定的用户图片或文档 ID。工作容器收到与租约关联的单向摘要标记。Gateway 的 work-transport 仅在用户输入中按标记填入 input_image 或提取的参考正文。首次正式请求缺本轮标记则停止，不静默丢附件。预热不计入正式请求。
每次新工作轮重新检查当前附件和最近 16 个带附件的已保存轮次，优先本轮，附件 JSON 合计预算 16 MiB。历史已清除或超出预算的内容只留占位，当前执行中的轮次沿用开始时加载的内容。工作控制记录不保存图片字节或解析正文。

GPT 工作轮次保存时，若当前 profile 已开启并配齐 Bark，完成或失败会在同一事务写入一条 `work_result` 通知，按 profile 和 turn 去重。通知只含固定状态和工作窗口深链，不发送原文；主动取消不提醒，不依赖主动唤醒日程。

工作受理前拒绝无法编码为 UTF-8 的损坏文字，不建立无法发送/保存的请求。原生审批提供 `availableDecisions` 时只发送其允许的单次决策；只提供 cancel 的命令提示将用户拒绝映射为 cancel，不扩大为会话或永久权限。

`POST /gateway/api/gpt-subscription/work`（Brain 转发到同一个 Gateway）接受 start/status/reply/stop/tool-claim/tool-result/grants/revoke；profile 来自既有 Gateway 鉴权上下文，浏览器不能传 proxy、worker scope 或真实授权。普通 responses 路径继续拒绝 work。窗口仍为 `engine=gpt_subscription, mode=work`，内部事件/聊天 raw 明确标记 `runtime=codex_app_server`。不接后台工作和工作唤醒。

工作状态携带服务端推导的 workspace_root 和待审批使用的 grants。reply 可在同一事务保存规则，grants 列出当前窗口及同 profile 长期授权，revoke 精确撤销。原生单次决定与 Dashboard 规则分离。正式历史查询无论是否包含 raw 均返回 request_id（旧记录为空字符串），供客户端恢复与解锁。

Haven 使用 `gpt_work_threads/requests/events/replies/grants` 五表，授权按 profile、session（空串为该 profile 全局）及规则键隔离，永久删除窗口时清理该窗规则，迁移可重入；请求 ID 同 profile 永久幂等，fingerprint 冲突拒绝，同窗与普通 GPT 准入互斥。native thread/rollout 保存在 worker 专用卷，Haven 只保存映射和控制事实；唯一用户可见聊天仍严格写入 conversation_turns。已登记原生工作窗口不能原位切引擎或模式。

每个新请求（含连续下一轮）先关闭旧原生进程、重新绑定授权租约；已有映射走 thread/resume，再 turn/start。仅查询进行中请求不重新派发。同轮工具续接共享 CacheGate，跨轮从同 profile/session 的已完成非预热推理数恢复热缓存保护。只有预热时保留证据，生成用量仍为未知。原生 declined 工具保存为拒绝错误。

恢复从持久 journal cursor 和原生 thread/resume/read 核对，不重新 turn/start；副作用未知保持 unknown，保存重试只写 Haven。审批 RPC ID、turn ID、item ID 分别保存，单次批准、CAS、过期和撤销生效；账号切换/断开和删除前必须撤销租约并确认停止。停止先取消准备/派发协程，已完成及正在保存的旧请求不得关闭同窗新任务；准备尚未建立 native Thread 时的确认停止仍保存 cancelled。独立推理证据记录真实 WS 请求 hash/usage，不冒充普通聊天 snapshot/body_hash 审计。隔离、配置、验收与回退见 [worker README](../integrations/codex_worker/README.md)。
