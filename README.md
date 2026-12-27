# Ombre Brain — Haven/Rain Fork

Ombre Brain 是一套以 Markdown 记忆桶为长期真源、同时提供 MCP 与聊天 Gateway 的个人连续性系统。

本仓库基于 [P0luz/Ombre-Brain](https://github.com/P0luz/Ombre-Brain) 二次开发。它保留原版的记忆桶、情绪坐标、遗忘曲线、向量检索和 Dashboard，并加入了保守召回、图关系、原文检索、跨窗口 handoff、画像、自我入口、照顾备忘、房间、Dream、自动写入门卫，以及 OpenAI / Anthropic 兼容 Gateway。

> 这不是原版 Ombre-Brain 的无改动镜像。请使用本仓库源码部署；旧 Docker 镜像和历史 compose 文件不包含完整 fork 能力。

## 设计目标

- **记得少一点，也不要记错。** 没有可靠证据时允许不召回。
- **原文、记忆和画像分层。** 原始聊天、长期记忆、短期状态、画像结论不互相冒充。
- **先找到直接证据，再做关联。** 图扩散不能凭空制造命中。
- **新窗口恢复连续性，不做全库倾倒。** handoff 只携带紧凑的自我、关系和近期上下文。
- **数据尽量可读、可改、可迁移。** 长期记忆保存在 Markdown；运行索引保存在独立 state 目录。

手机 App 使用记录由 dashboard 接收快捷指令 / 主屏 PWA 事件后写入 Haven 独立 SQLite；`device_activity` 可查询最近使用情况，后台唤醒可读取单行摘要。关闭事件可能漏记，时长按保守规则估算。接口与存储契约见 [reference](docs/reference.md#手机使用记录)。

Outlook 日历和 Microsoft To Do 通过个人微软账户设备码授权接入，`calendar` / `reminders` 可查询所有日历／列表，新建固定写入「言之」，修改小羊其他日历／列表须先获同意；接入与存储见 [reference](docs/reference.md#outlook-日历与提醒事项)。

## 系统组成

```mermaid
flowchart LR
    C["聊天客户端"] --> G["Ombre Gateway :18002"]
    G --> U["上游聊天模型"]
    G --> B["Ombre Brain :18001"]
    M["MCP 客户端"] --> B
    D["Dashboard"] --> B
    B --> K["buckets / Markdown"]
    B --> S["state / SQLite + JSON"]
```

| 组件 | 作用 | 主要入口 |
| --- | --- | --- |
| Ombre Brain | MCP 工具、记忆读写、召回、画像维护、Dashboard | `server.py`；VPS 默认 `:18001`，容器内 / Python 直跑 `:8000` |
| Ombre Gateway | 转发聊天请求，并在请求前注入经过门控的上下文 | `gateway.py`；VPS 默认 `:18002`，容器内 / Python 直跑 `:8010` |
| Buckets | 可读、可编辑、可同步的长期记忆正文 | `buckets/*.md` |
| State | embedding、moment、edge、原文、画像、提醒、自动化运行与候选等状态 | `state/` |

只需要 MCP 和 Dashboard 时可以单独运行 Brain；需要聊天客户端自动召回与注入时，应同时运行 Brain 和 Gateway。

## 记忆分层

### 1. 原文层

`raw_events.sqlite` 保存 user / assistant 原始对话，用于查原句、指定日期和长期记忆没有覆盖的细节。记录分为默认 `runtime` 与显式 `historical_archive` 两种 scope；普通日期召回、回顾、自动记忆和 handoff 默认只能读取 `runtime`，历史档案只有显式 `/api/search-raw`、只读窗口接口或专用后台流程才能读取。`GET /api/raw-conversations` 提供历史窗口目录，`GET /api/raw-conversation-events` 按窗口从最早消息开始分页，两者都硬限定 `historical_archive`。它不是普通语义记忆池，也不会自动整段注入。

Claude 官方与 Kelivo 导出由 `raw_archive_import.py` 流式筛选：未选窗口不会解析为标准化消息，也不会进入 Haven。白名单窗口会生成私密的“可见聊天＋推理”档案并保存到 `state/raw-archives/`，标准化可见正文仍写入同一 `raw_events` 底座；Claude thinking 与 Kelivo `reasoningText` 以独立 `metadata.thinking` 保存，历史查看接口可以折叠展示，但正文全文检索不索引 thinking。tool use/result、toolEvents、附件、文件和运行统计不进入 Haven；完整官方导出继续只留在用户本地。

旧档案若出现 Claude thinking 混入正文或 Kelivo thinking 不可见，先备份 `raw_events.sqlite`，再运行 `python repair_raw_archive_thinking.py --state-dir <state目录>` 查看 dry-run 统计；确认后追加 `--apply`。工具从已保存的私密归档回填，不要求重新上传完整官方导出，重复执行保持幂等。

询问“那天原话是什么”或给出明确日期时，应优先走原文 / 日期检索；当天没有证据，就不拿附近日期的语义记忆代替。

### 2. 记忆桶

每条长期记忆是带 YAML frontmatter 的 Markdown。推荐正文结构：

```markdown
### moment
发生了什么、哪些事实以后仍有用。

### original
需要保留的原句或细节。

### reflection
AI 对这段经历的理解、关系侧学习或以后应怎样做。

### affect_anchor
只保存情绪温度、意象或和弦，不作为主题命中的证据。
```

事件时间统一以 `metadata.event_time` 为事实源，通常保存完整 ISO 时间；`breath(date="YYYY-MM-DD")` 会按其北京时间年月日匹配。仅当桶没有 `event_time` 时才兼容旧 `metadata.date`，两者都没有的旧桶才回退到创建、更新或最后活跃时间，因此事件桶不会因实际建桶日期被错误带出。

并非每轮聊天都应该写桶。稳定偏好、边界、关系学习、重要事件和会影响未来的短期状态才值得进入候选；普通闲聊可以只留在原文或日印象里。

### 3. Moment、Node 与 Edge

系统会把 bucket 解析成更小的 Memory Moment，并建立 bucket / moment 的关系边。它们用于定位证据和有限扩散，但都是派生索引，不取代 Markdown 真源。

当前默认召回模式是 `graph`：

1. 用原始问题的 embedding、关键词与正文证据构建有界候选池。
2. 归一化问题、别名、Word Map 和已批准关系边只提供检索提示。
3. 统一 relevance 判断候选是否与本轮话题相关，再由 utility 判断是否值得注入。
4. session 排除与语义去重是候选阶段的硬边界。
5. 最终最多注入一张桶卡；关联记忆只显示简短名称与 ID。

`bucket` 模式可用于对照测试：它跳过 moment 图刷新和扩散，但仍执行统一 relevance 与 utility。

Gateway 使用单一路线生成正式结果：先把本轮分成 `none`、`explicit` 或 `contextual`，再对本轮有界检索池统一执行 relevance 和 `promote / neutral / reject` utility，最终最多注入一张桶卡。普通关键词或纯标题命中不能单独证明相关；明确回忆和可用前文的接续指代可优先，无法确定增量价值的自然 contextual 保持 neutral，完全重复才 reject。排序使用不含 freshness 的分数，长期记忆不会因为变旧而失去排序优势；重要度、相关性证据和 session 防重复仍保留。语义查询默认最多等待 5 秒；在 `query_timeout / query_failed / query_embedding_unavailable / query_embedding_failed` 时，`explicit` 只有“可信主题同时命中标题与正文 + keyword >= 0.65”才可降级进入 Utility；自然 `contextual` 则要求“可信主题命中正文 + keyword >= 0.83”。调用方主动关闭语义或仅有标题命中都不适用故障降级。`recall_shadow_debug` 是沿用的 Debug 字段名，记录统一决策审核、最终结果与未入选/拒绝候选，不再表示两套算法并行。Dashboard 提供的 session 排除 ID 会先从候选池移除，并在最终出卡时再次硬过滤。按天滚动时，排除集合跟当前模型 Context 同步：保留原文日内由 `hold` 写入/合并的桶、原文日 `breath` 结果展示过的桶，以及最新原文日或最近 context revision 重建后自动注入的桶。旧召回正文从 Context 剥离后，若没有其他排除原因，该桶重新参与召回。Hook 卡片会在正文后附最多一行显式关联边的桶名与 ID，不展开关联正文。

### 4. Word Map Lite

Word Map 是从记忆派生的词与共现关系，适合诊断和提供弱提示。它不是事实真源，也不能独立证明召回命中。停用词和过泛词会在进入锚点或词图提示前被过滤。

### 5. 年轮、独立 feel 与关系天气

- **年轮 comment**：再次阅读某条记忆后的感受，挂在源 bucket 上；只能陪伴可靠命中，不能单独诱发召回。源 bucket 被可靠召回时，年轮会按 `read_bucket` 的标签格式随正文返回；Dashboard 可逐条编辑或删除。
- **独立 feel**：没有源 bucket 的第一人称感受，保存为不带 `whisper` 标签的 `type=feel`；通过 `breath(domain="feel")` 独立读取，并按 `event_time` 倒序返回（缺失时兼容回退 `date`、`created`），不参与普通召回。已有源 bucket 的新感受统一用 `comment_bucket(kind="feel")` 写成年轮。
- **whisper**：只保留旧数据和旧客户端兼容；仍保存为带 `whisper` 标签的 `type=feel`，但不再作为当前写入方式。
- **日印象 / 关系天气**：描述某天的关系温度，不等同于当天事实清单，默认不作为直接 seed。

## 写入与维护

### 手动写入

`grow` 用于保存值得长期保留的记忆。`hold` 适合短暂抓住当前片段，`comment_bucket` 用于给已有记忆增加年轮。`hold` 成功时统一返回 `{status, action, bucket_id, bucket_name}`：`action` 为 `created` 或 `merged`。会话客户端会把成功 `hold` 返回的 bucket 记为当前原文期已写入，无论新建还是合并，都避免同一份内容紧接着被自动召回。年轮由 `comment_bucket` 单独写入。普通桶钉选会保存钉选前的 importance/type；取消钉选时恢复，旧无备份钉选桶回退为 importance 5 的普通 dynamic 桶，不再残留 999 权重。独立 feel 的钉选只表示在 Dashboard 的换窗快照和上下文拼接中默认纳入 feel 部分，不改变其 `type=feel`、importance、存储目录、衰减或读取行为，也不进入普通钉选桶分组。

历史版本已经丢失全部 feel 标记的桶不能安全自动猜测；仅可用 `scripts/restore_feel_buckets.py` 按人工确认的 bucket ID 恢复。脚本默认 dry-run，只有显式传入 `--apply` 才会把目标修正为 `type=feel` 并移回 `feel/沉淀物/`。

衰减引擎只计算用于排序的活跃得分。它不再自动把低重要度旧桶标为 `resolved`，也不再将低于阈值的桶归档；`resolved`、`digested` 和归档都只能由用户或 LLM 主动操作。

Journal 是独立目录，不进入普通搜索、浮现或注入。`hold(journal=True)` 会实际保存模型提供的标题与 `event_time`；Dashboard 的 journal 专属接口支持读取和修改标题、正文、作者、事件时间与锁定状态，`created` 始终保留为写入时间。

自动来源调用 `grow(auto=true)` 时会经过写入门卫：低价值候选可以静默，中等候选留待重复验证，高价值或多次出现的候选才进入正常写入。门卫只控制是否值得写，不替代最终的 bucket 合并和结构化。

### 自动总结

Daily Reflection 可根据当天聊天、已有 auto-memory 产物和近期记忆生成日印象或候选记忆。完整日记可以留在外部 RiJi / Haven-Diary；Ombre 只提取以后真的有用的部分。

#### 自动记忆

自动记忆不是“把每天聊天全部存进长期记忆”。后台会先按重叠窗口压缩当天原文，再从摘要中挑选稳定偏好、边界、暗号、承诺、关系锚点或仍会影响未来的项目状态。普通寒暄、重复内容和只在当时有效的流水应被丢弃。

`reflection.daily_chat_memory_mode` 决定候选去向：

- `review`：只生成待审候选，由人在 Dashboard 确认；默认推荐。
- `auto`：达到较高置信度的候选自动进入正常写入链路。
- `off`：关闭当天聊天的自动记忆整理。

#### 每周关系轨迹候选

Haven 的通用自动化底座以 `state/automations.sqlite` 持久保存日回顾与 `weekly_journey` 的启停、时分、下次运行、运行错误、任务 lease，以及两项任务各自的执行方式和实际 execution 记录。日回顾和手动对话切片共用 API、Claude Pro 或 GPT 订阅选择。GPT 使用当前共享账号和所选模型，消耗共享额度，失败不切换提供方。每周轨迹仅支持 API 和 Claude Pro。香港时区的“OB 日”固定为 04:00–次日 04:00，默认 04:30 生成并归到开始日；weekly journey 默认周一 05:00 触发，但星期只决定频率，不切断内容范围。Dashboard「自动化与状态」可调整两类任务的生成时间与执行方式，weekly journey 还可调整星期、协作者和首次“已梳理至”日期。

API 路线继续使用 Haven 已有的日回顾模型连接。Claude Pro 路线由 Haven 调度后调用 Dashboard 的受限内部 runner：只接受 `daily_review` / `weekly_journey`、固定 Sonnet/Opus ID、无工具、单并发、一次性 Agent SDK session，OAuth 凭据仍只存在 Dashboard `/home/cc/.claude`。Haven 只保存引擎/模型选择与非秘密运行结果；任何 Pro 额度、OAuth、网络或输出校验失败都会停止并显示，必须由用户人工换线后重试，不做自动 fallback。启用前按 [`ENV_VARS.md`](ENV_VARS.md) 在两端配置 runner URL/共享 token。

日回顾先汇总目标 OB 日内各窗口保存的用户与助手可见正文。完整材料不超过 `daily_review.max_input_chars` 时直接一次生成；只有超预算才压缩工作窗口的较早轮次，并为每个工作窗口保留 `work_tail_turns`（默认 10）轮最近原文。多个工作窗口轮流补回较近原文，不再从最终材料尾部整体截断；thinking 与 Bash、Read、Grep、MCP 等工具正文不属于日回顾输入。

正式日回顾保持独立生成：04:30 定时任务和 Dashboard 手动生成都直接调用 `DailyReviewEngine`，不依赖聊天切片 JSON。聊天切片保存在独立 SQLite 表组，不进入 bucket；当前仍是未完成、仅供人工检查的工作流，可在 Dashboard 按日期检查永久 message ID 原文、批准/拒绝、重切或显式运行任务。历史补生成在创建任务前必须展示消息数、预计输入 token 和调用次数，首次最多 14 个真实聊天日；后台暂不自动消费 `raw_exit` / `slice_recovery` 队列。切片目前没有关键词/向量召回，也不会注入正式聊天 Context。

`weekly_journey` 从上次人工确认的截止日下一天连续读取到最近完整 OB 日；失败两天后手动补跑会自然形成 7+2 天区间，下次周任务只处理剩余天数。积压单次最多处理最早 31 天，确认后再继续下一段。输入包括当前开放 journey、区间日回顾、新桶、独立 feel 与旧桶新增的 feel 年轮；旧 `daily_impression`、`weekly_impression`、`relationship_weather` feel 明确排除。同一协作者已有待确认/执行中/待重试候选时不重复调用模型。

候选只能经认证接口人工编辑、拒绝或确认。关系轨迹页显示输入完整性、原始 preview、当前 draft/revision/hash、证据桶和预计差异。编辑保存为新 revision 并保留原始 preview；确认只接收页面已展示 revision 的 hash，由服务端冻结 approved payload/hash。白名单执行器当前只注册 `weekly_journey`：`no_change` 不写 journey，但人工确认后与正常写入候选一样推进“已梳理至”；`append_current` 返回最多 5000 字符的 `revised_content`，把旧正文与新变化去重整合后替换开放阶段，不再在末尾追加周报式片段；`transition` 使用独立 `:close` / `:create` operation ID。候选完成与游标推进为同一 SQLite 事务；失败、拒绝、冲突和仅生成均不推进。

即使使用 `auto`，候选仍需经过记忆写入、去重和合并边界。原始聊天继续留在 raw events；自动记忆只保存脱水后仍值得长期带走的部分。

#### 日印象

日印象不是天气记录，也不是事件日报。它是 AI 对当天关系温度的第一人称小结：今天靠近还是疏远、轻快还是疲惫、哪些互动留下了余温。它可参考当天普通记忆、聊天原文、已经筛出的自动记忆和少量 Persona 事件；有直接材料时，不应让 Persona 的数字状态代替真实对话。

日印象保存为 `relationship_weather + daily_impression` 的 feel bucket。旧生成机制已经暂停，历史数据只保留人工查看/删除能力；它不进入普通主题召回，也不再作为 weekly journey 材料。周印象同样不作为当前写入机制。

#### Dream

Dream worker 在后台从近期记忆关系中生成一条潜伏梦。梦保留联想、意象和情绪运动，不承担事实总结，因此不能证明某件事真的发生过，也不能作为普通召回 seed。

梦境有两层开关：

- `dream.surface_enabled`：允许 `breath()` 在共振或新会话条件下浮现梦。
- `dream.inject_enabled`：允许 Gateway 静默加入一条 Dream Context；默认关闭。

梦被浮现后是否继续保留正文由 `retain_after_inject` 控制。关闭 Gateway 注入不会停止后台做梦，也不会影响在 Dashboard 中查看梦。

### 长期锚点与 self anchor

- `anchor=true` 是少量经过时间验证、未来仍应被想起的长期记忆。
- `self_anchor` 是 AI 自我连续性的只读核心，不参与普通召回竞争。
- `self_anchor.entry_bucket_id` 指定 handoff 使用的自我总入口；留空时选择排名最高的 self anchor。

原始 self anchor 不由后台画像模型改写。

### Favorite Memory：令 AI 印象深刻的记忆

Favorite Memory 表示一段对 AI 留下明显主观影响、并能说明原因的记忆。推荐标签是随身份名生成的 `<ai_name>_favorite`，例如 `haven_favorite`；通用标签 `ai_favorite`、`favorite_memory` 和旧 `haven_favorite` 仍兼容。

只有标签不够。正文必须包含 AI-side 的理由，新写入统一放在：

```markdown
### reflection
为什么这段记忆令 AI 印象深刻、喜欢它，或它改变了什么。
```

缺少 `reflection` 时，Favorite Memory 写入会被拒绝。Gateway 不会默认隔几轮自动塞入 favorite：`favorite_memory_interval_rounds` 默认是 `0`。用户明确询问“你最喜欢哪段记忆”“令你印象深刻的记忆”“我们之间重要的记忆”“哪一刻最重要”，或客户端显式请求 favorite 时，Gateway 才会在独立预算内最多选择少量带理由的记忆；普通主题召回仍需满足当前 query 的证据门控。

## Handoff、画像与自我入口

新窗口应调用：

```text
breath(mode="handoff")
```

或：

```text
breath(is_session_start=true)
```

handoff 是一次性的紧凑恢复，不是每轮注入。当前内容按预算组合为：

1. **自我**：只读的第一人称 self anchor 核心 + 后台维护的“现在的我”。
2. **User Portrait**：AI 目前怎样理解用户。
3. **Current Focus**：最近正在做什么。
4. **Relationship Portrait**：AI 怎样理解双方关系。
5. **Recent Continuity**：近期事件与上一阶段的连续性线索。
6. **照顾备忘**：已经到期、仍有效的照顾事项或上个窗口留给下个自己的行动话语。
7. **Optional Anchors**：极少量长期锚点。

画像由后台模型维护在 `state/portrait_state.json`，不会把高分 `profile_fact` 原文直接拼成画像。Stable 可在 Dashboard 手动编辑、锁定和回滚；首次画像默认需要手动生成，之后才按配置自动生长。

自我入口使用第一人称。“现在的我”可从选定 self anchor 与符合身份条件的历史 whisper 中更新；原始自我核心始终保持只读。旧的独立 `AI Self Portrait` 和 Gateway 每轮 `Portrait Memory` 已退休，兼容配置名可能仍存在，但运行时不会重新开启该旧注入。

### 照顾备忘不是长期记忆桶

照顾备忘保存在 `state/reminders.sqlite`，不会触发 embedding，也不会污染普通召回。它既可以是有时间或轮次条件的提醒，也可以承载“上个窗口想让下个自己记得做或说的事”。只有到期且仍有效的条目才进入 handoff。

它不替代长期 self anchor，也不替代旧窗口亲自写下的长期连续性话语；它负责的是可完成、可到期、可标记状态的行动意图。

## Gateway 注入边界

Gateway 支持：

- OpenAI-compatible：`POST /v1/chat/completions`
- Anthropic-compatible：`POST /v1/messages`
- 模型列表：`GET /v1/models`
- 注入调试：`GET /api/debug/injections`

动态注入以低噪声为原则，可能包含 Recent Context、Recalled Memory、Diffused Memory、关系天气或梦境；是否出现取决于查询类型、可靠性、冷却和预算。画像与自我入口只在 handoff 恢复，不在普通每轮重复注入。

`X-Ombre-Session-Id` 用来隔离会话短态和召回冷却。相同值共享同一会话状态；它不是 OpenAI 标准字段。为不同聊天窗口使用稳定、明确的名称即可，不要照抄他人的生产 session id。

查看一次召回是否真的注入，应以 Gateway 的 debug injection 记录或带 debug 的 payload 为准，不能只看搜索候选列表。

### Operit 上下文拆包

Operit 会把时间、设备、工作区、照顾备忘和其它 app context 包在 user message 或 attachment 中。如果原样转发，上游模型容易把系统配置、附件标题甚至照顾备忘误认成用户亲口说的话。

开启 `gateway.operit_context_rewrite_enabled` 后，Gateway 只对识别出的 Operit 文本请求做拆包：

- 从 user 正文中移除 `message_insert_extra_bundle`、workspace attachment 等外层包装。
- 稳定身份 / 配置材料进入 `Operit Stable Context`。
- 当前工作区、时间和照顾备忘等进入 `Operit Activity Context`。
- 用户真正输入的正文仍以当前 user message 转发。

工具续调和含图片等非文本内容的请求会跳过改写，避免破坏 tool protocol 或多模态 payload。拆包结果可在 Gateway injection debug 的 `operit_context_rewrite` 字段中检查。该开关默认关闭，普通 OpenAI / Anthropic 客户端不受影响。

### 上游选择与 Prompt Cache

`gateway.upstreams` 可以同时配置多个 provider。请求里的公开 `model` 先匹配对应 upstream，再通过 `model_map` 转成上游真实模型名；多个 upstream 时必须给出已配置的 model，避免静默发错站点。同一 upstream 可配置多个 key，遇到可重试错误时按冷却策略切换。

缓存策略跟随**最终选中的 upstream**，而不是全局猜测：

- `openai`：按 `X-Ombre-Session-Id` 添加 `prompt_cache_key`，支持的模型还可设置 `prompt_cache_retention`。
- `anthropic_explicit`：给 system、tools 和足够长的历史前缀放置显式 `cache_control`；适合 Claude 官方和多数 Anthropic-compatible 中转。
- `anthropic`：只发送顶层 `cache_control`，用于仅接受这种格式的中转站。
- 空值：不主动添加缓存提示。DeepSeek 等提供方仍可能自行执行前缀缓存。

Gateway 会兼容记录 OpenAI 与 Anthropic 返回的 cache read / creation / cached token 字段，可通过 `/api/debug/upstream-usage` 查看实际是否命中。缓存只减少重复前缀费用或延迟，不缓存 Ombre 的召回结果；每轮动态记忆仍会重新经过门控。

### Dashboard 配置热更新

Dashboard 保存模型、upstream、缓存策略、Operit 拆包和召回参数时，会把可热更新字段同步给正在运行的 Gateway，不必为了普通配置调整重启两个服务。非秘密运行参数写入 `state/config.runtime.yaml`，下次启动继续合并该覆盖层。

API key 不写进 YAML，而是单独写入持久状态目录的 `.env`（默认 `<state_dir>/.env`）；Brain 与 Gateway 启动时都会读取，容器重建后仍保留。Coolify 直接配置的真实进程环境变量优先级更高。保存响应会区分 `gateway_hot_reloaded`、`persisted_to_runtime_yaml`、`persisted_to_env` 或热更新失败，避免旧版“保存失败但部分运行态已经改变”的不确定状态。

Prompt 页面管理四类实际产品 Prompt：自动打标、记忆合并、独立日回顾和每周关系轨迹。用户覆盖保存在 Haven 的 `state/prompt_overrides.sqlite`，保存后下一次生成立即读取，重启和重新部署后仍保留；恢复系统默认会删除覆盖并重新跟随代码默认。页面只开放文风、关注重点、判断尺度和篇幅，同时只读展示运行时叠加、实际模型硬约束全文及模型返回后的程序校验，让用户能看到完整链路但不能覆盖安全边界。自动打标使用「记忆处理 → 脱水 / 打标 API」中的 Max Tokens、Temperature、Thinking，与同一模型的记忆合并共用，保存后热更新并持久化。JSON 协议、字段白名单、固定输入证据、独立表、journey 实质变化/不得编造、审批 hash 与零自动写入等边界仍由服务端追加并校验。旧“脱水压缩”已不再作为产品 Prompt：当前普通 `dehydrate()` 直接保留原文，不走旧 LLM 压缩链路。

### Persona State：语气护栏，不是另一套记忆

Persona 会在成功回复后读取本轮 user / assistant 对话，缓慢更新人格、关系和当前 session 的情绪状态。Dashboard 里看到的 mood、residue、inner thought 等“碎碎念”主要是可观察面：让人知道后台怎样理解这一轮，也方便发现主语误判或状态漂移。

它的实际作用是给后续回复一小段低权重状态指导，减少模型在相邻轮次里突然变冷、变得防御或换了一种关系语气。变化幅度受到上限约束，普通轮次可以批量记录；只有强关系或人格信号才应明显改变长期数值。

Persona 不是事实记忆，不能回答“发生过什么”，也不应覆盖 self anchor、画像或用户原话。关闭事件记录仍可保留数值状态评估；完全关闭 Persona 后，长期记忆和 handoff 仍可独立工作。

### “刚才聊了什么”与换窗连续性

Gateway 会把成功完成的 user / assistant 轮次持久保存到 `conversation_turns`。这张表也是 cc、Polaris 历史导入和未来 API 聊天共用的对话原文层；它不再按 `conversation_turns_max_entries` 自动删除旧轮次，该旧参数只保留调用兼容，运行时始终覆盖为 `0`。旧 `config.yaml` / `config.example.yaml` 即使仍显示 `500` 也不会生效。当问题包含“刚才、刚刚、上一句、之前那个”等近指表达时，Gateway 会从已保存原文中优先选择最近相关轮次，拼成 `Just Now Chat Context`，而不是用长期语义记忆猜测。

Dashboard 可把一个逻辑聊天切换为手动按天滚动：每个聊天日选择保留原文、仅保留对应日回顾或暂不带入。长期层可逐项选择钉选桶、未锁定日记、最近普通桶、feel 和随机高重要度桶；钉选内容由 Haven 保存为当前拼接版本的快照，CC 前台、后台唤醒、selfhost 和上下文审计复用，改桶不会立即改变 system prompt，只有显式保存滚动拼接配置才应用最新钉选内容。旧窗口首次请求补齐快照且不推进上下文版本，服务重启不刷新。除钉选桶外，普通桶候选会排除归档、噪音、已解决和已消化状态，实际拼接时也会重新检查，避免已经失效的旧选择继续进入上下文。Haven 为每条 user/assistant 消息分配永久 ID，并保存聊天日期；日期清单分别估算正文、工具、附件内容、召回、thinking、运行时时间戳、消息框架和 agent wake，占用无法从已清除旧附件恢复时会明确计为未知。每次保存滚动配置只新增配置 revision 与当时的 turn watermark，不逐请求复制整份上下文。CC 只用同 revision 的原生 session 续接，Haven 将 session ID 与 revision 成对推进并保留上一已知检查点，watermark 后的新消息留在原生会话自然增长；首次从固定窗口切换时，Dashboard 优先从 SDK 默认 transcript 完整迁移所选 raw 日期的 thinking、召回和工具链；以后每次重建只保留最新一个有对话原文日的 thinking 和动态召回，较早原文日的两类内容会直接删除且不在模型 Context 留占位符，设置页只显示已剥离的 token 估算。源缺失时只有用户明确同意才可退化为 Haven 可见正文恢复。前台用户轮与后台唤醒共用同一保真判定，非首次明确迁移找不到完整 transcript 时直接停止，不会静默改用 Haven 正文。对已经损坏且无法可靠对齐的滚动窗口，用户可在当前窗口明确确认：保留 Haven 页面历史和滚动配置，仅以当前 raw 日期的成功 user/assistant 正文创建全新 transcript，并舍弃旧工具、动态召回、图片、thinking 与未落库失败轮次；Dashboard 先持久化新 transcript，Haven 再以 CAS 原子切换当前 lane。selfhost 因无状态而每轮按当前选择重组。当前仍是人工维护，自动切片摘要不属于这一阶段。

每个 cc 协作者可手动指定一个主窗；该标记只控制 Dashboard 列表置顶，不自动改变上下文模式。软删除窗口时 Haven 同时清除置顶与主动唤醒记录，并拒绝后续 turn 写入，避免已删除窗口被后台活动隐式恢复。

cc/selfhost 严格写入可以携带 `request_id`、`expected_last_round_id` 与 `persona_id`：Haven 在同一事务中检查幂等、窗口协作者归属和最后轮次，冲突时拒绝分叉。已提交轮次可通过 `GET /gateway/api/conversation/turn?request_id=...` 读回（含 `raw_json`），用于跨重启、跨设备的持久幂等重放。

CC 与 GPT 共用窗口唤醒调度。总开关关闭时保留闹钟与分项设置，恢复后已到期的闹钟可立即执行。缓存保活默认关闭，开启后按成功请求时间排期，调用后台模型并消耗额度，缓存命中没有保证。原 GPT 低频心跳配置迁入保活，缺少刷新时间时等下一次成功请求再排期。长沉默与每日随机唤醒均可单独启用。

CC 主动唤醒复用同一严格写入：可见消息或无正文结果、wake event、按调用顺序的多闹钟操作（每窗口最多 5 条，失败不生效）、usage、cache refresh 和活动时间与轮次原子提交。缓存保活的临时暂停会在下一条用户消息进入模型前解除，也会在正式主动消息成功保存时于同一事务解除；no-op、失败和 deferred 不解除，总开关关闭也不会被自动开启。正常用户 turn 成功提交时只采样一次持久 conversation silence timer，幂等重试不重抽；下一条用户消息进入模型前会原子取消仍未触发的 timer。Haven Brain 每 30 秒按持久 `due_at` 原子领取到期任务，通过独立 Bearer callback 调用 Dashboard；Dashboard 取得同一 `SessionTurnCoordinator` 的后台执行权后才原子确认 run 并请求模型。Run、lease、重试和滚动 24 小时上限均保存在 `gateway_state.db`，服务重启不会重新采样或重复已落库的 `wake_id`。

Bark 是可见 agent wake 成功落库后的服务端副作用，不进入模型 Context，也不是 MCP。当前窗口开启 Bark 后，Haven 在保存正式 `assistant_text` 的同一事务中读取该轮版本化 `display_segments` 并创建持久 outbox；no-op、普通前台回复、模型失败和未落库消息不入队。首段使用正常提醒，后续段使用 passive 提示，默认间隔 1 秒、每轮最多 8 条；超出部分收束为打开会话查看的提示。worker 以持久 lease、唯一幂等键和指数退避保证失败重试及重启恢复，通知失败不回滚聊天。Profile 级 Bark server、device key 与可选 16 字节 AES-128-CBC key 只保存在 `gateway_state.db`，读取接口只返回掩码；点击通知通过 `/cc?session_id=...` 打开对应 Dashboard 窗口。

同一 Dashboard `session_id` 可在 CC Pro、CC API provider 与 selfhost 之间人工往返。selfhost 继续从 Haven 重放完整角色历史；CC Pro 与每个 API provider 各自拥有独立 Claude 原生 session 和已读游标，不共享凭据或隐藏上下文。进入某条 CC 线路时，Haven 中该线路尚未见过的成功 user/assistant 文字轮次会作为隐藏的 `<上次聊到这里>` 衔接块一次性补入；thinking、图片和文件内容不跨线路补入。只有目标线路成功写回后才推进其游标，不实现额度不足后的自动切换。

cc 协作者可分别维护基础 system 提示词和长期提示词模块：基础提示词存于 `cc_personas.base_prompt`，由订阅、API 中转站和 selfhost 共用，默认采用原 cc 闲聊模式提示词；cc 闲聊不再另加写死副本，工作模式则在 Claude Code preset 后追加同一份配置。模块有独立名称、正文、顺序和默认启停，组装时以 `【模块名称】` 标明边界；旧的单块提示词会兼容为一个默认开启模块。每个聊天窗口只持久保存与协作者默认不同的启停覆盖；两种执行器都在下一轮按当前有效模块组装 system。selfhost 每轮直接重组，Claude Code 链路在组合变化时用原 SDK session 重建空闲 query，因此保留聊天上下文，同时让新提示词生效。

`/cc` 私有附件保存在 `buckets_dir/cc-attachments`，SQLite 的 `conversation_attachments` 保存窗口/轮次归属、类型、文件名、MIME、大小、SHA-256，以及文档的受限解析正文。图片接受压缩后的 JPEG/PNG/WebP（单张 ≤2MB），上传时保存文件头中的宽高和按 Anthropic 视觉缩放规则得到的 token 估算；文件接受 PDF/DOCX/MD/TXT/CSV（单个 ≤4MB，为 Dashboard/Vercel multipart 留出请求体余量），并保存实际注入包装的正文 token 估算。解析正文只用于该窗口模型上下文，不进入长期记忆或召回。读取必须通过 Gateway Bearer 鉴权，不生成永久公开 URL；严格写入在同一事务中把有序附件绑定到轮次并纳入幂等指纹。图片与文件可分别单个或按窗口分类清除：删除原文件，文件还会擦除解析正文，但历史保留对应占位元数据和已计算 token；永久删除窗口会同时删除该窗口的附件记录和文件。Dashboard 的“窗口减负”另行复制并瘦身 Claude 本地 transcript，Haven 只原子保存新 lane 指针、保护规则与释放记录，稳定的 Dashboard session 和 `conversation_turns` 原文不会复制。

这里要区分三层限制：**存储层不按轮数裁剪**；列表和聊天页面可以分页读取（例如每页 100 轮），分页不会删除数据；Just Now、handoff 和模型请求仍会按各自的时间范围、条数与 token 预算选取一部分原文，避免把整库塞进一次请求。

因此，这不是真正的无缝共享上下文。新窗口里的模型看不到旧窗口的隐藏上下文；系统只是从完整原文库中选择少量对话重新拼接进本轮输入。连续性取决于：

- 旧轮次是否经 Gateway 成功完成并被保存。
- 新窗口是否仍连接同一套 Gateway 与 state。
- 所需记录是否进入本次召回或 handoff 的时间范围、条数和 token 预算。
- 截取后的片段是否包含回答所需的完整因果和指代。

因此它适合接住“我们刚才说到哪了”，不保证还原旧窗口全部上下文。更长的阶段连续性由 handoff 的 Current Focus / Recent Continuity 补充；具体旧事件仍应查询 bucket 或 raw events。`X-Ombre-Session-Id` 会影响 session 状态和冷却，但 Just Now 也可以从同一 persona profile 下的近期跨窗口轮次中取材。

## 快速部署

GPT 工作模式支持每轮最多四个图片或文档附件。网关在发往模型时加载图片或提取的文档正文，附件不会自动写入项目目录。

独立 GPT 工作模式可选接入 Dashboard、Haven 的逐窗口 Git 副本。上线需同步更新独立 worker 并按环境变量表配置项目权限，保留三个原卷。普通工作审批可按窗口或长期记忆，关键 Git 变更单独确认。独立 GPT 工作模式是可选新增服务：固定 Codex App Server 执行前台文件/命令和已配置 MCP，Gateway 继续唯一管理 SIWC，Haven 保存工作控制状态与正式聊天，原生历史使用 worker 专用持久卷。它不启用后台工作或工作唤醒；普通 GPT 聊天及 CC/selfhost 继续原线路。新增服务、私有端口、隔离、三卷持久化、离线/真实验收及回退见 [worker 部署说明](integrations/codex_worker/README.md)，配置唯一见 [ENV_VARS](ENV_VARS.md#独立-gpt-工作-worker可选默认未启用)。这份构建资料不代表已部署或已完成真实验收。

GPT 主动唤醒复用 Haven 的闹钟、对话沉默检查、Followup、调度与 Bark 通知，并支持长沉默和每日随机唤醒。真实调度默认关闭，启用前须完成 GPT 工具接入合并及聊天可靠性验收。开关配置见 [环境变量](ENV_VARS.md#cc-主动唤醒-runner)。

Outlook 为可选集成，Brain 容器的配置及微软应用注册要求见 [ENV_VARS](ENV_VARS.md#outlook-日历与-microsoft-to-dobrain)，授权凭据随 state 卷持久化。

GPT 订阅传输层为可选能力，仅供本人非商业使用。Gateway 通过独立 Node 辅助进程管理 ChatGPT 授权、刷新、模型列表、可取消的文字流、单张用户图片和函数续接。图片复用 Haven 会话附件。Dashboard 复用现有 MCP 开关及权限执行工具，并通过 Gateway 将结果交回同一轮。Dashboard 负责接入 Haven 人设、钉选、召回、日回顾和已有轮次表。服务端请求登记用于防止重启后重复生成或执行，取消及失败的部分回复随中断状态一起保存。接口与持久化契约见 [reference](docs/reference.md#GPT-订阅授权与传输gateway)。

Dashboard 经 Brain 访问 GPT 时，`/gateway/api/gpt-subscription/*` 使用现有 Gateway 内部连接转发到独立 Gateway，保留流式和取消行为。Brain 不另存授权或启动第二个 GPT 传输实例，也不需要挂载 GPT 密钥。GPT 上下文审计复用现有面板，在 Haven 持久保存无正文的发送前指纹并关联真实用量；记录缺失或送达未知时明确保留未知，契约见 [reference](docs/reference.md#GPT-订阅授权与传输gateway)。

GPT上游传输默认使用WebSocket全量发送，所有聊天窗口及主动唤醒统一走同一条传输路径，无需配置profile/session名单或为此关闭主动唤醒。同窗跨轮、主动唤醒与工具步骤复用连接，每次仍发送完整输入；不同profile/session/persona保持隔离。连接只属可丢弃运行态，聊天事实仍在Haven数据库；断线、取消、工具或保存状态不明时不会自动重发生成或重做工具，也不会静默降级为HTTP。如需手动回退，使用[传输配置](ENV_VARS.md#GPT-订阅聊天gateway可选)；正常使用无需新增环境变量。默认行为随新版部署生效，不代表真实长聊天缓存收益已验收。

启用前须人工确认 Gateway 实际持久卷、运行账号及可信 profile，按 [环境变量要求](ENV_VARS.md#GPT-订阅聊天gateway可选)准备独立密钥 secret，再按[管理工具说明](integrations/gpt_subscription/README.md)在本机登录并通过 SSH stdin 交接。镜像包含固定版本的 DevKit 和 Node；CI 会构建并测试辅助进程。授权密文和 host ID 随 buckets 私有子目录持久化，密钥需单独挂载与备份；缺少或更换密钥不会自动清空已有授权。当前传输接口要求单个 Gateway worker/实例负责该数据卷；不要启动共享该卷的第二个 Gateway。上线仍按现有分支验收和完整 SHA 发布流程进行。

### 推荐：交互式脚本

Linux / VPS：

```bash
bash scripts/one_click.sh
```

安装完成后可使用仓库快捷入口：

```bash
./ob
```

脚本可选择只运行 Brain，或运行 Brain + Gateway，并提供更新、诊断、备份、迁移和向量库维护入口。

### 手动 Docker Compose

完整双服务示例见 [`compose.hk.yml`](compose.hk.yml)：

```bash
cp config.example.yaml config.yaml
# 按下方“配置”章节创建 .env 并填写所需密钥
docker compose -f compose.hk.yml up -d --build
```

默认示例端口：

- Brain：宿主机 `18001` → 容器 `8000`
- Gateway：宿主机 `18002` → 容器 `8010`

部署前请按实际环境修改 compose 的路径和端口。生产环境至少要持久化：

```text
/srv/ombre-brain/buckets
/srv/ombre-brain/state
/srv/ombre-brain/config.yaml
```

`buckets` 可以谨慎地交给 Obsidian / Syncthing 管理；`state` 含 SQLite 和运行索引，不要放入双向同步目录。

仓库根目录的 `docker-compose.yml` 与 `docker-compose.user.yml` 保留历史兼容用途，不是此 fork 的完整生产入口。

### Coolify VPS Compose 栈

[`compose.coolify.test.yml`](compose.coolify.test.yml)保留旧Compose配置供追溯，其中的SHA构建方式已不用于当前线上发布，不能把该文件当作Coolify现行配置。资源名和历史`haven-test`路径为避免迁移后改名风险而保留。Brain与Gateway的实际服务配置以Coolify为准。

该栈保留以下持久化约定：

```text
/srv/ob-data/haven-test/buckets → /data
/srv/ob-data/haven-test/state   → /state
/srv/ob-data/haven-test/config  → /config
```

Gateway首次启动时会把镜像内的基础配置初始化为`/config/config.yaml`；Brain只读该持久配置。运行时配置仍写入`/state/config.runtime.yaml`。用户于2026-11-30确认：线上已不再使用`HAVEN_RELEASE_SHA`选择发布版本，无需查看或更新该变量。现行发布流程为推送`main`触发原有自动部署，不沿用旧的SHA变量更新步骤，也不要求用户重复核对构建来源。回滚需另行确认，并按当前部署配置执行。部署后以构建/部署输出确认目标版本，并确认Brain与Gateway健康；分支push本身不表示已上线。

上游模型密钥只注入 Gateway 服务；Brain 与 Dashboard 不得接收 `OMBRE_GATEWAY_UPSTREAM_API_KEY` 或各 provider 的真实 key。多 upstream 应通过各自的 `api_key_env` 引用 Gateway 私密环境项。

该栈现承接 VPS Haven 正式流量；Dashboard 通过 Coolify 内网访问 Brain，公网 Remote MCP 入口由 Brain 的 Coolify 域名与专属 API Key 保护。升级前按 [Claude 接入清单](#mcp) 核对专属密钥、内网服务名与代理。Zeabur 数据已落后于 VPS，不能把旧 Zeabur 地址作为直接回切目标。

启用 CC 主动唤醒时，按 [`ENV_VARS.md`](ENV_VARS.md) 同时配置 Brain 的 wake runner URL/共享 token 与 Dashboard 的同名 token；Compose 已把两项透传给 Brain。缺少任一项时 Brain 会保持 scheduler 关闭，不会在内存中创建替代计时器。

若日回顾或 weekly journey 要使用 Claude Pro，Haven Brain 还需要 Dashboard runner 的完整 URL 与共享 token，Dashboard Application 需要同一个 token；变量名和注入边界见 `ENV_VARS.md`。默认 API 选择不需要这两个变量。

### Python 直跑

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp config.example.yaml config.yaml
python server.py
```

需要 Gateway 时另开进程：

```bash
python gateway.py
```

本地 stdio MCP 与远程 `streamable-http` 的选择由 `config.yaml` 的 `transport` 控制。

## 配置

完整字段和注释以 [`config.example.yaml`](config.example.yaml) 为准。最先需要确认的是：

| 配置 | 作用 |
| --- | --- |
| `identity` | AI 名字、用户名字和别名 |
| `buckets_dir` / `state_dir` | 长期正文与运行状态的位置 |
| `dehydration` | 总结、打标和画像维护使用的模型 |
| `embedding` | 语义候选生成；可接任意兼容 embedding API |
| `reranker` | 可选重排；资源不足或延迟敏感时可关闭 |
| `gateway.upstreams` | 聊天模型上游和模型路由 |
| `memory_diffusion` | 图召回、扩散和门控参数 |
| `reflection` / `daily_review` / `portrait` | 已暂停的旧日印象、独立日回顾与画像维护策略 |
| `weekly_journey` | 每周 journey 候选的时区、输入边界与输出 token；模型连接复用 `daily_review` |
| `raw_events` | 原文存储和检索配置 |
| `word_map` / `dream` | 默认可关闭的派生能力 |

常用密钥应放在 `.env`，不要写进公开的 `config.yaml`：

```dotenv
OMBRE_API_KEY=...
OMBRE_EMBEDDING_API_KEY=...
OMBRE_GATEWAY_TOKEN=...
OMBRE_DASHBOARD_PASSWORD=...
```

其它 provider key 由 `gateway.upstreams[*].api_key_env` 指向对应环境变量。日回顾如需独立密钥可设置 `OMBRE_DAILY_REVIEW_API_KEY`；留空会复用 Reflection 密钥。RiJi / Diary 集成使用自己的 `MCP_BEARER_TOKEN`，它不是 Gateway 或 Dashboard 的访问令牌。

示例里的 embedding 模型只是远程兼容配置，不是硬依赖。更换模型或维度后应重建向量索引；小型本地 embedding 也可以通过 OpenAI-compatible 服务接入。

## 客户端连接

### 跑团接入

Brain 的 HTTP 模式在同一端口提供独立 TRPG 服务：言之连接 `/trpg/player/mcp`，DM 连接 `/trpg/dm/mcp`；两套 FastMCP 的 session manager 随 Brain 主 lifespan 启停，使用 stateless streamable-http。独立 token 的配置与容器分发见 [ENV_VARS.md](ENV_VARS.md#跑团-mcpbrain-http-端口)。这些端点不使用 Claude 公网 MCP 密钥。Dashboard 服务端用 Gateway Bearer 调用 `/trpg/api/*`，接口与请求体见 [reference](docs/reference.md#跑团brain独立于记忆系统)。

跑团数据独立持久化到 `state/trpg.sqlite`，状态目录使用既有 `OMBRE_STATE_DIR` / `config.state_dir`，未指定时用 `<buckets_dir>/../state`。不写记忆桶、聊天归档或召回；每个 profile 同时只绑定一局未结束的局。结束永久保留团录、角色卡、检定与前情提要，局只读且不能删除；模组可软删除，进行中局使用的模组不能删除，已结束档案仍可读取软删除模组。玩家接口通过存储层统一获取过滤后的视图，不返回守秘人原文、GM 备注、另一位玩家的私聊、未公开线索或暗骰日志。DM 仅通过自己的 MCP 搜索/读取模组和修改游戏状态；phase 收尾由 Dashboard 调度器调用带预期 phase 的 CAS 接口。

模组上传 JSON 必须包含 `title`、`system:"coc7"`、`public_intro`、`keeper_overview` 和四个数组：`scenes[{id,title,keeper_text}]`、`clues[{id,title,text,handout}]`、`npcs[{id,name,keeper_text,sheet}]`、`pregens[{name,occupation,sheet}]`。根级可选 `id`（字母、数字、下划线或连字符；省略则生成），同 id 的软删除模组可覆盖并恢复，未删除的同 id 模组返回 409。场景/线索/NPC 的 id 全局唯一。角色卡白名单为 `name/occupation/characteristics/hp/hp_max/san/san_start/mp/luck/skills/background/notes`，数值为 0–100 的整数。开发样例仅使用 [假模组](tests/fixtures/trpg/fake-module.json)。上传响应只含标题与场景/线索/NPC 数量，列表只含 id/标题。Dashboard 可单独获取预设调查员来选卡；DM 可写公开与守秘人两份前情提要，玩家只能看到公开版（接口契约见上述 reference）。

言之只拥有 `get_table(since_seq)`、`get_my_character`、`get_clues`、`submit_action(text)`、`roll_check(check_id)` 五个工具；游戏行动必须经 `submit_action` 提交，最终回复作为桌边话。DM 可以读取 `overview`、场景/线索/NPC id 或 `pregen:索引`；`create_character(owner,sheet={"pregen":索引})` 可复制预设卡。`secret_roll` 默认 owner 为言之，也可明确指定玩家/NPC。所有掷骰由 Haven 用 `secrets` 完成，模型不得编造点数。

部署需保留 state 数据卷，并给 Brain 配置独立 MCP 密钥；本服务不调用模型。Dashboard 跑团会话独立于聊天归档，挂玩家 MCP 与 Ombre Brain，使用协作者全量提示词和跑团说明；每局模型设置与 SDK 续接运行态保存在此库。DM 容器由后续阶段接入。

### MCP

Claude App 使用一把专属 API Key 调用 Brain 的现有 MCP 工具，包括记忆读写。持有密钥的客户端拥有这些权限，请仅用于自己的 Claude 连接器。工具用法见[工具说明](docs/Tool%20Guide.md)。

1. 部署时按[环境变量](ENV_VARS.md#claude-app-公网-mcp-api-key)给 Brain 单独配置新密钥和可信内网主机名。核对 Dashboard 实际使用的直连地址，必要时加入容器完整名称。保留原 HTTPS 域名和 Host，只允许可信反代访问公网入口，禁止公网直达 Brain 端口。不要把共享网络中的不可信容器视为内网客户端。
2. 在 Claude 的[自定义连接器](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)填原 HTTPS 根地址加 `/mcp`，登录方式选择 **API key**，发送方式选 **Authorization: Bearer**。只粘贴密钥本身，Claude 会添加 Bearer 前缀。不要把密钥写进网址、聊天或工具参数。
3. 添加后核对工具列表。无需额外授权页或定期重新登录。此前的 OAuth 连接需要重新添加，旧令牌不再有效。
4. 丢失或不再使用时，在部署平台替换或清空专属密钥并重建 Brain，确认旧实例退出。旧密钥对新请求失效。换钥后在 Claude 更新密钥。仅移除客户端连接不会撤销服务端密钥。

这项设置仅控制 Brain MCP。Dashboard 内网调用、GPT 订阅、跑团和 REST 各自沿用原有配置。

### OpenAI-compatible 客户端

VPS 默认部署将客户端 Base URL 指向：

```text
http://your-host:18002/v1
```

Python 直跑或直接访问容器内部服务时使用 `http://127.0.0.1:8010/v1`。

并使用 `OMBRE_GATEWAY_TOKEN` 作为 Bearer token。支持自定义 header 的客户端可以增加：

```text
X-Ombre-Session-Id: main
```

### Dashboard

VPS 默认部署访问：

```text
http://your-host:18001/dashboard
```

Python 直跑或直接访问容器内部服务时使用 `http://127.0.0.1:8000/dashboard`。

Dashboard 可查看和编辑 bucket、画像、独立日回顾、记忆图、房间门口状态、提醒与调试状态。生产环境请设置 `OMBRE_DASHBOARD_PASSWORD` 并通过 HTTPS 暴露。

### 原文写入与检索 API

两个原文端点属于 Brain，并复用 Dashboard cookie 鉴权。先登录并保存 cookie：

以下 curl 使用 Python 直跑端口 `8000/8010`；VPS 默认部署请将 Brain 的 `8000` 替换为 `18001`，Gateway 的 `8010` 替换为 `18002`。

```bash
curl -sS -c ombre.cookies \
  -H 'Content-Type: application/json' \
  -d '{"password":"YOUR_DASHBOARD_PASSWORD"}' \
  http://127.0.0.1:8000/auth/login
```

写入一组 user / assistant 原文：

```bash
curl -sS -b ombre.cookies \
  -H 'Content-Type: application/json' \
  -H 'X-Ombre-Session-Id: my-session' \
  -d '{
    "source":"manual-import",
    "conversation_id":"example-001",
    "events":[
      {"role":"user","text":"你还记得那句话吗？","created_at":"2026-07-11T21:00:00+08:00"},
      {"role":"assistant","text":"记得。","created_at":"2026-07-11T21:00:03+08:00"}
    ]
  }' \
  http://127.0.0.1:8000/api/ingest-raw
```

端点只接受 user / assistant 原文；system、developer、tool、记忆注入块和客户端自动附件会被拒绝或清理。相同 source + event hash 会去重；相同 source + source_event_id 但内容变化会报告 conflict，不会静默覆盖。历史导入传 `usage_scope=historical_archive`，并可使用 `check-canonical`、`archive-chunk`、`archive-commit` 三个认证动作做正式导入前查重和私密原档幂等上传。

按原句和日期检索：

```bash
curl -sS -b ombre.cookies -G \
  --data-urlencode 'q=那句话' \
  --data-urlencode 'since=2026-07-11T00:00:00+08:00' \
  --data-urlencode 'until=2026-07-12T00:00:00+08:00' \
  --data-urlencode 'role=assistant' \
  --data-urlencode 'limit=20' \
  http://127.0.0.1:8000/api/search-raw
```

`/api/search-raw` 同时支持 GET 与 JSON POST，可用 `source`、`role`、`conversation_id`、`session_id`、`since`、`until`、`usage_scope` 过滤。默认只查 `runtime`；历史档案必须显式传 `usage_scope=historical_archive`，人工审计可传 `all`。`q` 留空时返回过滤范围内的最近原文。

### Claude Code / Codex Hook 端点

Brain 提供会话启动用的紧凑 handoff 文本：

```bash
curl -sS 'http://127.0.0.1:8000/breath-hook?mode=handoff&session_id=claude-code&max_tokens=1200'
```

Gateway 提供按当前 prompt 快速取 0–5 张记忆卡的 hook API：

```bash
curl -sS \
  -H 'Authorization: Bearer YOUR_GATEWAY_TOKEN' \
  -H 'Content-Type: application/json' \
  -H 'X-Ombre-Session-Id: claude-code' \
  -d '{
    "query":"继续处理昨天的召回问题",
    "max_cards":2,
    "max_chars":1200,
    "include_diffused":false
  }' \
  http://127.0.0.1:8010/api/hook/recall
```

返回值同时包含结构化 `cards` / `recalled_ids` 和可直接注入的 `additional_context`。客户端 hook 仍需要一层小适配：读取当前 prompt、调用端点，再把 handoff 文本或 `additional_context` 放进该客户端认可的上下文字段。

仓库的 [`.claude/settings.json`](.claude/settings.json) 与 [`.claude/hooks/`](.claude/hooks/) 提供 Claude Code 接线示例。公开脚本默认连接本机 `127.0.0.1:8000/8010`；远程部署应在被 Git 忽略的 `.claude/settings.local.json` 或本机环境中设置 `OMBRE_HOOK_URL`、`OMBRE_GATEWAY_HOOK_URL`、`OMBRE_GATEWAY_TOKEN`，需要隔离测试会话时再设置 `OMBRE_HOOK_SESSION_ID`。不要把真实 VPS 地址或 token 写进 tracked 文件。

Claude Code 2.1.107 已完成真实烟测：SessionStart 能收到 UTF-8 handoff，UserPromptSubmit 能收到 Gateway Recall Notes。

Codex CLI 0.144.1 也已完成纯 Ombre Gateway 端到端烟测：仓库级 `.codex/hooks.json` 的 `UserPromptSubmit` hook 返回 `additionalContext`，内容确实进入模型的 developer context；测试时关闭本地 SQL cards，确认召回只来自 Ombre Gateway，而不是本地卡片误注入。

Codex 接线时注意：

- 非交互调用使用 `codex exec`；Codex CLI 的 `-p` 是 `--profile`，不是 Claude Code 风格的 print 模式。
- 仓库 hook 不需要手动启动 `codex app-server`。自制客户端或长进程集成可以使用 app-server，但它不是普通仓库 hook 的前置条件。
- 修改 `.codex/hooks.json` 后，用 `/hooks` 检查并信任当前 hook。Windows 命令请显式配置 `commandWindows`。
- 烟测 prompt 应使用自然、简短的真实问题。把“hook、developer context、bucket id”等验收指令混进 prompt，会污染实际召回 query，可能让保守门控返回空结果。
- 真实 Gateway 地址和 `OMBRE_GATEWAY_TOKEN` 只放在被 Git 忽略的本机配置或环境变量中，不要提交到公开仓库。

## 常用 MCP 工具

| 工具 | 用途 |
| --- | --- |
| `breath` | 浮现记忆、按 query/date 查询、执行新窗口 handoff；`domain="pinned"` 一次读取钉选桶全集（受 `max_tokens` 总预算约束） |
| `grow` | 写入或合并长期记忆 |
| `hold` | 写入一条长期记忆（持久记忆桶）；成功返回 `{status, action, bucket_id, bucket_name}` |
| `read_bucket` | 读取指定 bucket 原文与全部年轮；journey 额外列出证据桶名称与 ID |
| `read_daily_reviews` | 按日期范围或最近若干已结束日历日只读当前独立日回顾；返回缺失日期，不暴露来源窗口 |
| `comment_bucket` / `delete_bucket_comment` | 添加或删除年轮 |
| `profile_fact` | 管理带证据的画像事实 |
| `reminder_create/list/update` | 管理独立照顾备忘 |
| `room` | enter / write / read / list / leave / open；私密条目、来访封存与便条，锁只限制 open |
| `calendar` / `reminders` | Outlook 日历与 Microsoft To Do 查询、创建和修改；北京时间，新建固定写入「言之」 |
| `trace` / `pulse` / `introspection` | 近期轨迹、系统脉搏与内省 |
| `search_chat` | 按关键词搜索聊天原文（FTS5 + LIKE）；支持日期/角色/会话过滤和排除当前窗口 |
| `get_chat_context` | 按 turn_id 展开某条聊天记录的前后 N 轮上下文 |

Journey 是关系阶段索引，不属于普通召回池。普通关键词、向量、日期、开窗浮现和关联扩散都不会带出 journey；Dashboard 使用独立关系轨迹页查看并人工纠错，普通记忆库不混排。显式调用 `breath(domain="journey")` 只返回阶段目录，选中其中的 `bucket_id` 后再用 `read_bucket(bucket_id)` 读取完整阶段记录与证据桶名称/ID；需要核实时再按证据 ID 读取原桶。普通聊天 MCP 和通用 Dashboard 新建入口都不能创建、追加、修改或删除 journey；公共 `hold` 即使传 `journey=True` 或 `domain="journey"` 也会拒绝，阶段状态只由 Haven 后台生命周期维护，认证的 journey 专用 REST 接口保留人工纠错能力。

`read_daily_reviews(start_date, end_date, last_days, persona_id, max_tokens)` 直接读取独立 `daily_reviews` 表。显式日期范围为闭区间；未传范围时默认读取截至昨天的最近 7 个香港日历日，`last_days` 与显式范围不能同时使用。多协作者环境必须指定 `persona_id`。返回日期、正文、协作者、是否经用户编辑、更新时间、缺失日期及截断状态，不返回 `source_session_ids`。它读取当前最新版日回顾，但不会修改窗口创建时已经冻结的最近三天快照，也不进入 bucket、普通 recall、搜索、关联扩散或 journey 自动写入。

维修与回填工具不应塞进普通聊天客户端的日常提示词。完整说明见 [`docs/Tool Guide.md`](docs/Tool%20Guide.md)。

## 运维与验证

VPS 默认部署健康检查：

```bash
curl http://127.0.0.1:18001/health
curl http://127.0.0.1:18002/health
```

Python 直跑时对应端口为 `8000/8010`。

常用脚本位于 [`scripts/`](scripts/)：

- `bootstrap_update.sh`：更新旧部署。
- `update_deploy.sh`：更新并重新部署。
- `doctor.sh`：检查配置、目录和服务。
- `one_click.sh` / `./ob`：交互式备份、迁移和向量库维护。
- `build_word_map.py`：重建可选 Word Map。

VPS 的 Backblaze B2 加密备份范围、计划、恢复步骤和验收记录见 [`docs/operations/vps-backup.md`](docs/operations/vps-backup.md)；对应宿主机脚本与 systemd 单元的非秘密源文件位于 [`ops/vps-backup/`](ops/vps-backup/)。

修改召回逻辑后，至少分别验证：

1. 直接相关的问题能命中正确 seed。
2. 泛词、停用词和语气词不会独立召回。
3. 图扩散只在可靠 seed 后出现，且只给摘要。
4. 明确日期 / 原句问题不会被附近日期替代。
5. `/api/debug/injections` 中的最终可见注入符合预期。
6. `recall_shadow_debug.effective_bucket_ids` 与实际注入一致，且通过 Utility 但未获单卡位的候选仍可观测。

## 已知边界

- embedding 负责找候选，不负责判断事实正确；模型更大不必然召回更准，延迟却通常更高。
- 动态召回仍会增加首 token 前的准备时间，瓶颈可能来自远程 embedding / reranker、首次冷启动和图扩散，而不只来自上游聊天模型。当前版本已经在启动时预热 query plan、bucket、moment graph、词法 profile 与 relevance facets，并缓存评分输入、复用 moment graph、过滤陈旧 moment / edge，减少重复计算与无效扩散；远程模型的网络往返仍是剩余的主要可变延迟。可通过 injection debug 中的 `prepare_timing_debug.steps_ms` 区分 `semantic_candidates`、rerank、diffusion 等阶段，不要只凭总耗时猜瓶颈。
- Prompt Cache 缓存的是发送给最终 upstream 的稳定前缀，不缓存 Ombre 的动态召回结果；它可以降低重复前缀的费用或上游处理时间，但不能消除每轮 embedding、门控和扩散成本。
- reranker、query planner、Word Map 和图扩散都是辅助层，不能越过统一 relevance 与 utility。
- `profile_fact` 是带证据事实；Portrait 是后台模型对多条材料的稳定理解，两者不应直接等同。
- Persona State 是短期状态，不是长期身份真源。
- Dream、relationship weather、comment 和 affect anchor 不能单独证明当前话题。
- `gateway.portrait_memory_*` 为旧兼容字段；旧的每轮 Portrait Memory 已退休。
- 派生索引损坏时应从 Markdown / raw source 重建，不要把 SQLite 当唯一真源。
- 每周 journey 可手动或定时生成候选，但始终没有自动确认或定时自动写入路径。

后续记忆系统工作统一从 [`docs/memory-system-roadmap.md`](docs/memory-system-roadmap.md) 开始；更细的行为边界见 [`docs/memory-layer-contract.md`](docs/memory-layer-contract.md)，当前召回实现见 [`docs/recall-pipeline.md`](docs/recall-pipeline.md)；正式部署见本文「部署」与 `AGENTS.md`。

## 测试 / Testing

测试套件覆盖规格书所有场景（场景 01–11），以及 B-01 至 B-10 全部 bug 修复的回归测试。

The test suite covers all spec scenarios (01–11) and regression tests for every bug fix (B-01 to B-10).

### 快速运行 / Quick Start

```bash
pip install pytest pytest-asyncio
pytest tests/                          # 全部测试
pytest tests/unit/                     # 单元测试
pytest tests/integration/             # 集成测试（场景全流程）
pytest tests/regression/              # 回归测试（B-01..B-10）
pytest tests/ -k "B01"               # 单个回归测试
pytest tests/ -v                       # 详细输出
```

### 测试层级 / Test Layers

| 目录 Directory | 内容 Contents |
|---|---|
| `tests/unit/` | 单独测试 calculate_score、topic_score、时间得分、CRUD 等核心函数 |
| `tests/integration/` | 场景全流程：冷启动、hold、search、trace、decay、feel 等 11 个场景 |
| `tests/regression/` | 每个 bug（B-01 至 B-10）独立回归测试，含边界条件 |

### 回归测试覆盖 / Regression Coverage

| 文件 | Bug | 核心断言 |
|---|---|---|
| `test_issue_B01.py` | resolved 桶不再自动归档 | `update(resolved=True)` 后桶留在 `dynamic/`，搜索仍可命中，得分 ×0.05 |
| `test_issue_B03.py` | float activation_count 不被 int() 截断 | 1.3 > 1.0 得分，`_time_ripple` 写入 0.3 增量 |
| `test_issue_B04.py` | create() 初始 activation_count=0 | 新建桶满足冷启动条件，touch() 后变 1 |
| `test_issue_B05.py` | 时间衰减系数 0.02（原 0.1）| 30天 ≈ 0.549，非旧值 0.049 |
| `test_issue_B06.py` | w_time 默认 1.5（原 2.5）| `BucketManager.w_time == 1.5` |
| `test_issue_B07.py` | content_weight 默认 1.0（原 3.0）| 名字完全匹配得分 > 内容模糊匹配 |
| `test_memory_maintenance_contracts.py` | 衰减不改生命周期 | `run_decay_cycle()` 不调用 bucket update/archive，兼容统计字段仍保留 |
| `test_issue_B09.py` | hold() 保留用户传入的 valence/arousal | 用户值优先于 analyze() 结果 |
| `test_issue_B10.py` | feel 桶 domain=[] 不被填充 | feel 桶保持 `[]`；dynamic 桶正确填 `["未分类"]` |

> **测试隔离**：所有测试运行在 `tmp_path` 临时目录，绝不触碰真实记忆数据。
> **Test isolation**: All tests run in `tmp_path` — your real memory data is never touched.

---

## License

原项目代码遵循原仓库的 MIT License。本 fork 新增内容的个人学习、自用、非商业二改与商业使用边界见 [`NOTICE.md`](NOTICE.md) 和 [`LICENSE`](LICENSE)。

### 言之的房间

旧暗房已合并为 `room`。房间索引与便条在 `state/darkroom/rooms.json`，原条目 `entries.jsonl` 保留并首次加载迁移，封存来访在 `visits.jsonl`；文件由 dashboard 保存在 `YANZHI_FILES_ROOT/.room/<room_id>/`，打开时只列清单、不移动。cc 聊天只展示进出门牌；浏览器房间列表和时间线不含过程或便条，未打开的详情只含门牌，打开后的详情可读条目和来访过程但始终省略工具便条。handoff 只含房间数量。官端 claude.ai 直连 MCP 没有聊天里的门，工具调用过程会被看到，这是已知限制；自建引擎暂不提供 room。dashboard 房间页展示已打开的条目、文件与来访过程，HTML 使用作品沙箱播放器。滚动窗口门牌由 Haven 按 session_id + context_revision:chat_day 冻结，标题为「【我的房间 · 今天的门牌】」；浏览器上下文核对只看到已封存，固定 handoff 的「言之的房间」节仅有数量。固定说明由用户在协作者提示词模块中维护。

### GPT 上下文与力度

GPT 模型目录可返回当前授权线路声明的上下文容量和支持力度；未知值保留未知，不使用固定 12 万作为模型容量。Dashboard 手聊可单独请求公开思考摘要，与正文分流；未请求摘要的唤醒沿用原行为。窗口力度保存在现有会话 JSON 中，并通过 `reasoning.effort` 发送；详细字段与兼容规则见 `docs/reference.md`「GPT 模型能力与力度」。
