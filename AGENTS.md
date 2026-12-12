# Ombre-Brain-Haven 项目规则

Ombre Brain 记忆系统后端（Python FastMCP + Starlette，Brain `server.py` + Gateway `gateway.py` 双进程），和前端 ob-dashboard2 一起部署在 VPS，由 Coolify 管理。

本仓库的项目入口是 `AGENTS.md`。Claude Code 通过 `CLAUDE.md` 的 `@AGENTS.md` 读取。Codex 从父目录或其他工作副本开始时，先核对实际目录、分支和本文件。技术细节按需查 `docs/reference.md`。

## 开工必读

| 什么时候 | 读什么 |
|---|---|
| 每个工作窗口 | 本文件、配套 Dashboard 的 `MAINTENANCE_CONTRACT.md` 和 `AGENTS.md` 中的「协作规范」「Git 与部署」，按执行者对应的规则处理 |
| 涉及 Dashboard、VPS、Coolify、发布、回滚 | dashboard 仓库 `AGENTS.md` |
| 动召回 / 排查召回问题 | `docs/recall-pipeline.md`，再进代码 |
| 动记忆系统整体方向 | `docs/memory-system-roadmap.md` |
| 找模块、REST 路由、实现细节、调试命令 | `docs/reference.md`，先 Grep 再定点读 |

## 协作规范

- Codex 沿用用户全局准则。由主助手统筹跨仓库任务、验收并提出提交建议。小羊确认范围、目标分支及发布影响后才可提交并推送。合并或推送 `main` 上线须取得对应授权。CC 与后台任务保留各自权限。
- 未经小羊明确授权，Codex 主助手和子 Agent 不得调用 OB 工具或从数据库、日志等途径访问私人记忆和待办。开发和测试优先使用合成数据与隔离环境。

## 文档职责

- `AGENTS.md`：入口、必读清单、硬规矩。
- `docs/reference.md`：当前已经成立的模块、路由和实现契约，不记录阶段进度或后续窗口任务。
- 系统级总览、部署和客户端接入以 `README.md` 为准；环境变量以 `ENV_VARS.md` 为准。
- `docs/handoff/README.md` 记录复杂交接与历史档案的状态，正文按需查阅。
- `docs/archive/`：已停用部署指南及旧内部规格 / 合并记录，仅供追溯，不作为现行契约。
- 给外部模型的行为指引：`CLAUDE_PROMPT.md`、`docs/Tool Guide.md`。
- 跨仓库改动完成后，按相邻 dashboard 仓库的 `MAINTENANCE_CONTRACT.md` 判断需要同步的文档。
- 待办和技术债按 Dashboard `MAINTENANCE_CONTRACT.md` 铁律 4、5 分流。Codex 在本地工作笔记中接续任务，CC 沿用 OB Todo。只有复杂未完事项需要专项交接。

## 持久化与迁移

- 需要跨重启、跨部署或跨设备保留的 cc 配置和用户数据，以 Haven 持久层为事实源，不能把进程内存、临时目录或浏览器状态作为唯一存储。
- 数据库表结构变更必须兼容已有数据库，初始化迁移必须可重复执行；同时补旧库升级和重复初始化测试。
- 会话数据的新增、读取和删除必须保留 `profile_id` 隔离。旧表做不到安全隔离时，宁可暂不删除并记录技术债务，不得扩大删除范围。
- 含密钥配置不能返回浏览器；浏览器只接收掩码后的值。

## 验证与 Coolify 发布

- 涉及 VPS、Coolify、发布、回滚或 Dashboard/Haven 跨仓库联动时，开始前必须同时读取本文件与相邻 `ob-dashboard2/AGENTS.md`；不能只读当前仓库规则。
- 修改 Haven 代码后运行与改动对应的测试；涉及持久化契约时至少覆盖迁移、幂等、冲突和隔离边界。
- 用户于2026-11-30确认：线上早已不再使用`HAVEN_RELEASE_SHA`选择发布版本。不得要求用户查看或更新此变量，也不得沿用旧的「deploy-haven更新SHA后部署」步骤。仓库遗留的Compose及workflow不代表当前线上发布配置。
- 用户确认的现行流程是推送`main`触发原有自动部署；获批发布后按此流程执行，不再要求用户重复提供构建来源。功能分支push不触发这条发布流程。发布后仍须确认实际版本与健康状态，不再以Zeabur deployment作为验收目标。
- 发布后必须查看构建/部署输出，确认采用了目标版本，并等Brain与Gateway都恢复`Running (healthy)`；只看到GitHub push成功不算部署完成。
- 回滚按当前实际部署方式选择已确认的旧版本。旧代码可能与当前正式数据不兼容，实际回滚前必须再次取得用户确认，不得为了验证路径擅自让正式数据运行旧代码。
- 每次涉及可部署代码的任务收尾，都要主动告诉用户“本次是否需要上线”。需要上线时给出上述点击路径；不需要上线时明确说“本次不用部署”。不得默认 commit/push 已经更新 VPS。
