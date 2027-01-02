# Project lessons

## 2027-01-02 — 工具下线时核对模型实际收到的提示

使用 debug、review 和 retro。`8f8ffa4` 移除了提醒的 `complete` 工具入口，子 Agent 的动态快照标题仍宣称可以调用它，旧审计脚本也因调用已删除的方法而中断。下线工具时核对实际生成的提示、评测集合和审计复现入口，并在已有回归中检查快照标题与工具能力一致。

## 2027-01-01 — 架构命名

方案选定后按职责命名。生成架构图时区分进程名、组件职责与历史决策代号，核对代码、日志、测试和当前文档是否一致。

## 2026-12-27 — 月度提醒要验证下一次和以后每一次

- 同一时间戳可能对应不同规则。固定 30 日与每月最后一天在二月重合，三月分开。创建、查重、修改和重新调度都要保留用户指定的日历规则。验证时从原话和追问开始，跨过短月后再多走一个月。
- 把写后回读和到点投递分开验证。测试要覆盖写入返回成功但规则丢失、同一时刻再次轮询和多条提醒同时到期。下次时间在未来，只能说明这一次尚未到期，历史触发次数要单独读取。
- 回归入口见 `tests/README.md` 的 Monthly recurrence and polling。

## 2026-12-17 — 月、年提醒的创建与回执

使用了 debug、build、review 和 retro。

两次创建都在写库前被时间单位校验拒绝。起初只核实了手动创建的记录，漏查了原始请求。单独放开单位后，原文识别仍会把“半年以后”降为无时间待办。回复和次日主动消息还可能在创建失败后承诺成功。

复现时保留原始时间、时间说法和工具参数，替换私人事项。对照数据库触发时间、当轮回执与后续消息计划，确保三者一致。隔离库重放两次仅有一条有效提醒，到期前一秒查到零条，到期时查到一条，发件箱为空。

## 2026-12-16 — 私聊回执与对话历史

- 技能：retro。
- 经过：直接写入发件箱后，回执用了“补设”描述内部处理，已发内容也没进入下一轮私聊上下文。
- 目标行为：确认提醒时用自然语言说清事项和时间。核对发送结果后，按消息 ID 验证原文与时间在私聊历史中各出现一次。缺失时只同步已发记录，避免重发。
- 证据：三条微信出站均返回 1000，私聊历史仍停在前一天。同步后历史从 15 条变为 18 条，末尾三条与出站记录逐条一致。

## 2026-10-18 — Capability changes require all active prompt paths

A capability update must reach first-use chat, routing, character policy,
onboarding, reminder detection and proactive follow-up together. Injecting only
an existing task's status leaves first-use capability questions ungrounded and
old refusals in conflict. Keep provisioning seeds on the canonical character
prompt to prevent obsolete instructions from returning.

Evidence: a new no-prior-job regression failed on empty capability context, then
passed after configured capability injection; the real model passed 11 routing
cases covering research/docs, capability questions, ordinary chat and external
writes.

## 2026-10-18 — Audit test meaning before optimizing test counts

Distinguish collected parameter cases from independent test functions. Compare
fixture context and implementation before deleting identical-looking assertions:
the same body can cover different protocols or different safety inputs. Preserve
the real regression and remove only redundant setup, input, and assertions.

An async task surviving a delay does not prove its failure path ran. Inject the
failure at the dependency boundary, observe the handler, verify cleanup, and
cancel and await test-owned tasks. Here, a five-second isolation test passed even
with the channel disabled; its replacement rejects both an unexecuted startup
and an escaped exception, while completing in roughly 0.03 seconds.

See [test-suite audit](verification/test-suite-maintenance-2026-10-18.md).

## 2026-10-29：手动补齐提醒需同时落实重复频率（retro）

- 纠正：排查睡觉提醒漏设时间后，手动补齐时擅自设为一次性，用户明确纠正为每天，造成一次生产数据返工。
- 目标行为：修复作息类提醒时，把钟点和重复频率作为同一份意图核对；频率未明确时不能把一次性当作已确认需求。读回验证须同时包含下次触发时间、时区、周期类型、间隔和状态。
- 证据：用户指出“不应该是一次性的，而是每天的”；生产更新 matched=1、modified=1，读回 recurrence={enabled: true, type: daily, interval: 1}，下次触发 2026-10-30T02:00:00+08:00，status=active。

## 2026-11-12：迁移应核对实际进程环境，并验证真实启动路径

- 技能：debug / review / retro。
- 本次迁移发现仅按 `.env` 的键复制 PM2 环境，会遗漏旧进程单独注入的阿里云语音凭据；目标业务启动前已补齐并核对实际新进程值。迁移核对以“配置文件 + 业务实际环境”共同为准，忽略 SSH/编辑器等宿主环境时仍逐项保留应用凭据和开关。
- PM2 6.0.14 的 `ForkMode.js` 使用 `interpreter.includes('bun')`，`/home/ubuntu/.../python3` 也命中，令两个 Python 服务执行 Bun 的 JavaScript 启动器而失败。此路径使用直接执行绝对 Python 路径、`interpreter=none`、脚本放入 args 的写法；入口本已采用同类写法，环境不变。迁移验收必须包含 PM2 真实启动及重启计数观察，模块导入不能代替启动。
- 收发验收先确认字段语义；时间字段筛选未能准确隔离本轮记录后，改用最终 BSON 的 ID 集合差集，确认新机新增入站和回复均 handled，并结合用户实际收到回复作证，不把旧记录计入验收。
- 证据：本次 `docs/ops/migration-status.md`；新机私密材料 `runtime-env-verification.json`、`final-restore-verification.json`、`live-message-acceptance.json`，以及已安装 PM2 源码和启动错误日志。文档不记录密钥、用户消息或身份标识。

## 2026-11-12：外接盘备份先验证卷来源，再验证完整落盘

- 技能：review / retro。
- `/mnt/f` 已存在但最初指向 WSL 根盘，而非 Windows F 盘。备份前以 Windows Get-Volume 与 findmnt 共同确认卷来源，挂载 drvfs 后才写入，避免把用户指定的外接盘备份误存进 WSL。
- 本轮使用 `.partial` 保存传输中归档；归档及内部 492 个文件 SHA-256 全部通过，再由 Windows 对 F 盘正式文件复核相同哈希。确认有效备份后才删除本任务的打包临时材料，保留原业务数据和既有回滚材料。
- 证据：`docs/ops/volcano-user-data-backup-2026-11-12.md`，本地私密证据 `f-backup-final-verification.json`。备份范围与完整系统恢复镜像分开说明。

## 2026-12-11 — 上下文检索按记录归属验证索引和召回（retro）

- 证据：一次慢回复触发 21 次关键词集合扫描。整对象匹配 `metadata` 既未利用现有范围索引，也会漏掉带时间戳等额外字段的记录。生产角色知识带有用户归属，角色 ID 仅能区分角色。
- 检索变更时，覆盖真实入口的关键词和向量路径，核对各类记忆的角色和用户范围，并验证带额外元数据的历史记录仍可召回。用生产索引的 `explain` 验证候选范围，允许复用已存向量做只读探测，再以真实收发记录确认消息链路。
- 部署 `2c7e52c` 时，生产探测的 9 次关键词查询都走 `migration_memory_scope`，执行时间合计 5 毫秒。9 次向量查询也通过范围核对。
