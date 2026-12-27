# 独立 GPT 工作 worker

本目录是新增服务的构建与私有控制接口，不替换 Gateway，不包含授权存储。固定 Codex `0.171.0-alpha.13.2`；构建保留完整官方平台资源，并检查主程序、code-mode host、bwrap、rg 均存在。当前 Dockerfile 面向 Linux x64。

## 数据与隔离

- Gateway 的 `gpt_work_store.py` 在既有 `gateway_state.db` 中保存 profile/session 所有权、窗口到 native Thread 的映射、唯一请求、租约、原生事件和审批回执。聊天正文仍严格写入原 `conversation_turns`。
- `/state` 是可信监督进程独占的控制日志及 UID 分配表；`/native` 是原生历史专用卷；`/workspaces` 是独立工作目录卷。三个卷必须一起保留，不能只备份 Thread ID。
- 每窗口使用不同的非 root UID、0700 原生目录和工作目录。工具不继承监督进程环境，无法读取 root 进程的控制令牌。监督进程本身以 root 运行，仅保留 SETUID、SETGID、CHOWN、KILL、DAC_OVERRIDE，分别用于分配隔离 UID、目录归属、停止全部同 UID 后代及读取/删除其他 UID 的 0700 原生目录；工具进程降权后没有这些 capabilities，且有 no-new-privileges。启动时拒绝 native/workspace 卷中缺少 UID 映射的目录，避免不配套恢复后复用 UID。
- 这是不同于临时实验的正式配置：不能把同 UID 的控制服务和 `danger-full-access` 工具放在一起。原生 `danger-full-access` 仅在上述外部容器 + UID 边界内使用；`untrusted` 审批策略由服务端强制覆盖，浏览器无法选择策略或 cwd。
- 不挂载 Haven 数据、真实授权、加密密钥、宿主 home、Docker socket。不挂载部署主仓，按下方 Git 接入方案准备副本；每窗口默认可写的 `/workspaces/<scope>` 已持久化，不会直接修改部署主仓。

原生命令仍使用 `shell_environment_policy.inherit=none`；仅显式设置固定 PATH、当前窗口 HOME 和 C.UTF-8，避免登录 shell 缺少基本命令路径，同时不把租约或监督令牌继承给命令。逐键 CLI 配置由固定版无推理 smoke 验证接受；环境策略说明见 [官方配置说明](https://learn.chatgpt.com/docs/config-file/config-advanced)。

## 部署差异

环境变量只在 [ENV_VARS.md](../../ENV_VARS.md) 维护。`compose.example.yaml` 是新增 worker 的审查样例，**不是当前线上 Compose**。

1. 构建 `docker build -f integrations/codex_worker/Dockerfile -t haven-codex-work .`。
2. 将 Gateway 与 worker 接到私有 control 网络。按 ENV_VARS 配置 Gateway 工作代理监听该网络中的本机地址，默认仅回环。worker 的 9130、Gateway 的 9124 不映射公网端口。
3. 配置匹配的控制令牌和私有代理地址。worker 不获得 SIWC token；每轮仅接收 Gateway 的随机可撤销租约。
4. 配置三个持久卷、只读根、cap-drop、最小 supervisor capabilities、资源限制和健康检查。不要把工具用户改为 root。
5. 首次只能做无推理检查；真实推理、正式部署与 main 合并分别需要用户授权。

Gateway 的 `work-transport.mjs` 独占私有代理端口；当前要求每个部署只运行一个 Gateway 工作监督实例。多副本部署不能让各实例争用同一端口或同一 worker scope。

## 项目开发

按环境变量表配置指定 profile 和两仓凭据后，首次新工作轮（含已有窗口）用窗口 UID 并行准备 `dashboard`、`haven`，成功才从临时目录改名。保留现有 Git 目录，不自动拉取或重置。同名占用、符号链接、拉取失败均向模型标注状态。切换窗口前推开发分支，其他窗口按需 fetch，不共享未提交改动。配置停用不会清除已有副本。

项目凭据只传给独立 UID 19000 的 Git 进程及其可信子进程。窗口 Git 通过固定 SSH 适配器和本机 Unix socket 连接，校验双方 UID，由监督进程校验绑定。受信临时裸仓只处理两个固定远端，不加载窗口 Git 配置。接收时只允许单个分支，主分支、非快进和删除通过原生审批通道核对实际目标和对象 ID。更新以原远端版本为条件，失败先 fetch 核对。命令层也可能要求单次确认。分支名限 ASCII 字母数字、下划线开头及点、斜线、连字符。一次最多接收 100 MiB，临时裸仓使用 /tmp 空间。项目依赖在工作目录安装，Python 使用 venv。

单独更新 worker 镜像与部署配置，保留原有网络、配套卷和限权，禁止把令牌带入项目目录。先验证无推理启动、凭据隔离和只读拉取，真实推送、模型验证另行授权。在隔离 Linux 下以 root 运行 `python3 integrations/codex_worker/acceptance/test_projects_linux.py` 使用两个临时上游验收，不连接真实远端。

## 协议与恢复

网关允许同一租约在预热或推理完成后替换空闲连接，保留缓存检查，排队或执行中拒绝接管，不重发请求。失败轮次的 generation_error 只写入已知错误分类和面向用户的说明，未知错误不复制原始诊断。

新线程首次注入 MCP 目录。恢复时只与同 profile、同窗口紧邻的已保存成功请求比较，目录未变就跳过；变更、清空、前次失败或状态不明时重新注入。每轮仍核验实际工具权限，召回资料独立注入。原生历史压缩后可调用 `haven_mcp_catalog` 查询最新目录。

Gateway 工作代理在每个出站请求内保留首份及每次变化的目录，仅移除符合旧版 developer 参考块格式的连续同版目录副本。保留同块召回、对话和工具结果，不改原生历史或已记录的用量。独立增量帧不跨帧推断目录。透传原生 UUID 格式的 `session-id` 和 `thread-id`，保留请求自带的缓存键；实际命中量仍只取上游 usage。

`POST /control` 只接受服务端控制令牌；scope 由 Gateway 对可信 profile/session 派生。仅开放 bind、events、close、RPC 白名单和 RPC reply。原生 request id、turn id、item id 分别保留。执行前同步写入 dispatch journal，原生事件追加写入并 fsync；Gateway 使用持久 cursor 去重。

浏览器离开只断开轮询，Dashboard 服务端 monitor 和 Gateway 继续处理原请求。MCP 调用在 Haven 先 CAS claim，再由现有 Dashboard 执行器复查开关与 allow/ask/deny；执行结果未知或服务进程消失后，不重新 claim 或重跑工具。Dashboard 依据服务端规则或用户决定向原生审批发送单次结果，授权规则由 Haven 保存，超时或停止后不再接受旧回复。

停止及撤销先取消并等待原派发协程，再确认 worker 清理；已完成和正在保存的旧请求拒绝停止，不得关闭同窗新任务。App Server 正常退出或崩溃均按窗口 UID 清理脱离进程组的后代，反复扫描直到没有存活进程才确认结束。只删除精确 scope 的原生历史及控制日志，保留其他窗口、UID 预留和工作目录。

Gateway/worker 重启后只读 journal、resume/read 原生历史来核对结果，绝不自动 turn/start。无法确认副作用时维持 `unknown` 并锁住同窗新请求。保存失败进入 `saving`，仅重试同一 Haven 幂等保存。成功 `done` 必须晚于严格保存；中断/失败的部分正文和已知工具结果与正常完成可区分。

推理只经 Gateway 的上游 WebSocket；HTTP fallback 返回 503 并停止当前租约。请求模型或上游声明的响应模型与租约不匹配时停止。首个真实请求允许冷缓存；已有真实完成证据后，输入至少 1024 token 却 cached=0 则停止。usage 缺失或非法时保留未知并停止，不显示伪造的 0%。没有上游自动重试，也不因恢复而重跑已派发的 turn。

## 验收与回退

离线测试：`python -m unittest discover -s tests -p test_gpt_work.py`；订阅目录 `npm test`；Dashboard 新协议测试及普通 GPT 回归。Windows asyncio 测试需要本机 socketpair，受限沙箱会阻塞；必须在允许本机回环的环境运行。

必须另做 Linux 容器无推理验收：完整程序与资源、native thread/inject developer/resume 的顺序及持久化、不同 UID 间目录和 supervisor 环境不可读、停止命令全部后代、重启后三卷恢复、私有端口、只读根和权限。mock 通过不能代替此项。

真实验收的临时代理可用 `acceptance/preload.mjs` 加载独立预算保护；它不在生产 worker 镜像的复制范围内，也不由普通 Gateway 启动。参数唯一维护在 ENV_VARS 的验收小节；账本独占创建、发送前持久记录保守输入 reservation、计入 prewarm，达到请求/输入/输出阈值或出现未知请求/用量时阻止后续推理。离线验证：`node --test integrations/codex_worker/acceptance/budget.test.mjs`。preloader 仍需与实际临时执行编排一起验收，单元测试通过不代表真实任务通过。

缓存诊断使用独立新批次，启动前按 ENV_VARS 核对 probe 设置和授权。先发一条只需简短回复的固定文字，随后在同一窗口直接发第二条，不插入 native-read、不换模型、不调用工具。两轮都经过重新绑定。账本 prefix 区分预热、首帧、同租约续接和新租约，增量帧不声称可比较完整前缀。完整帧与首个完整请求比较模型、指令、工具、缓存键和推理配置，记录变化字段名与连续相同的输入项数，不记录原文或缓存键值。相同项数不等于服务端缓存 token 数。遇到零命中、未知用量或断线即结束，不能据此自动增加预算。

`acceptance/run.py` 是显式授权后才启动的临时 stdio 控制器：使用新 SQLite 库、合成窗口和合成 MCP 回执；现有 SIWC 只经 Gateway 官方客户端及刷新锁访问。交互控制台传命令时使用 ASCII JSON 或标准 UTF-8 文件输入，避免 Windows 控制台编码损坏正文。同批预算接续必须保留累计计数、无未知请求且未耗尽上限，旧失败请求不重发。真实批次结果及未覆盖项只保存在 handoff 和独立证据目录，不据此宣称部署完成。

之后才申请限定任务及真实推理预算，覆盖调查→改测试项目→运行测试、审批/拒绝、停止、手机离开接回、缓存与 token 刷新。回退时关闭新入口、停止独立 worker，保留三卷与 Haven 映射；普通 GPT chat、CC/selfhost 沿用原线路，不回滚正式数据库。
