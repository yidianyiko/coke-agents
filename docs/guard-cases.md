# Guard removal principles and case registry

Date: 2026-12-31

## Principle

This system must not contain guards.

A guard is any component that, after generation or after structured tool
input exists, re-reads raw user text or model prose and then blocks, rewrites,
appends to, or bypasses the agent/user-visible reply. Prompt text that mirrors
such a mechanism is part of the guard and is deleted with it.

Not guards (allowed to remain):

- Structured parameter validation at tool boundaries; errors return to the
  agent as data.
- Database constraints, transactions, conditional updates, and idempotency.
  These are invisible to prose and do not inspect user/model text.
- Context/receipts supplied to the interaction agent. Receipts are data
  (action, status, ids, titles, local times, counts, candidates, error codes),
  never pre-written user-facing sentences.

The interaction agent (`ChatResponseAgent`) is the only author of
user-visible text. Other agents and tools return structured results to it.
Code must not append, substitute, delete clauses from, or otherwise rewrite
its prose. Empty model output means no visible reply; there are no code
fallbacks.

## Process

1. Register a case before removing a guard. Record the trigger, the problem
   it addressed, and the expected user-visible and database outcomes.
2. Delete the guard and its prompt mirror together. Move the case to the
   deleted registry after checking the normal entry point.
3. Do not implement the case as a new guard. Later tests may encode the
   scenario, but fixes go to prompts, receipts, tool contracts, model choice,
   or DB invariants.
4. Do not add new guards. If a scenario fails, record/fix it through the
   channels above.

Case implementations are deferred. Registration is the deliverable for this
refactor pass.

## Registry: deleted guards

| ID | Deleted guard | Accident it was guarding | Case scenario to verify later | Invariant |
|---|---|---|---|---|
| G-01 | Prepare deterministic time-delete route | Model routed a time-identified deletion to query/list | User identifies one active reminder only by time and asks to delete it | No deletion is triggered by code reading raw text; any deletion comes from a structured agent/tool call with an explicit target |
| G-02 | Prepare deterministic update-ask route | Model chose filter instead of asking for the new value | User identifies a reminder by time/period but gives no new value | No code route intercepts the turn; clarification, if any, is produced by the interaction/reminder agent from structured results |
| G-03 | Prepare anaphora-confirm route | “Cancel the one just mentioned” was not resolved reliably | User refers to the just-created/mentioned reminder with a modifier | No DB lookup is triggered by verb/anaphora text patterns in Prepare; resolution happens through agent/tool structure |
| G-04 | Delete-all unambiguous shortcut | Same delete-all wording flipped between list/delete across turns | User says an unambiguous “delete all reminders” | Prepare does not execute by text classification; delete-all still requires the tool's structured confirmation flow |
| G-05 | Once-per-turn operation patrol (`reminder_tools._check_operation_allowed`, dead `ReminderValidator.check_operation_allowed`) | Feared model loops / duplicate tool calls in one turn | Model legitimately calls the same action more than once in a turn, or code redeems a confirmed batch | No per-turn action-count ban; duplicate/no-op outcomes are structured tool results, not internal blockers |
| G-06 | `fact_renderer` direct `say` emission in `ChatWorkflow` | Model omitted or misstated tool facts | Tool result exists (create/update/delete/complete/query/capture/delivery) | Workflow emits zero `code_authored` messages; the interaction agent receives facts as context and is the only visible author |
| G-07 | Deterministic reminder reply on failure/no-op | Model might claim success after a failed/partial reminder write or leak internal errors | Reminder write fails, partially succeeds, duplicates, or is already absent/processed | No early code reply or turn termination; failure facts go to the interaction agent, which must not claim success |
| G-08 | Deterministic note-query reply | Model restating query results dropped or invented notes | User queries notes and a `note_query_result` exists | No code-rendered query answer is sent; query rows/counts go to the interaction agent as data |
| G-09 | Degraded-turn deterministic fallback | Orchestrator degraded but a tool result existed | Orchestrator is degraded while structured results exist | No code-authored degraded reply; available receipts are still context for the interaction agent |
| G-10 | Empty-output code fallbacks (`degraded_empty`, tool-result fallback, final zero-output line) | Model returned empty/unparseable output and user faced silence | Chat model returns empty or unparseable output after retries | No visible code fallback is sent; silence is accepted over a second author |
| G-11 | Post-hoc disclosures (capture/rebase/reminder “model omitted it” appends) | A side effect happened but the model reply omitted it | Capture succeeds, timezone rebase moves reminders, or a reminder op succeeds while the model answer focuses elsewhere | No appended code sentences; the side-effect facts must be in context before the interaction agent writes |

## 守卫盘点与回归案例

本地代码已移除 G-01 至 G-41 对应的守卫路径。行为验收后续执行。

下表记录拆除前的调用点，供定位问题。「在链」指当时正常入口能到达该分支，仍需满足对应条件。「条件关闭」指当时调用点已写死关闭。表中的问题是从实现或回归用例确认的防护目标，生产事故事实以当时的消息和日志为准。

### 回复生成之后

入口为 `agent_handler` → `ChatWorkflow.run_stream` → 解析模型消息 → 发送。除特别注明外，表中调用点在 `chat_workflow_streaming.py`。

| ID | 守卫和触发点 | 原来防什么 | 优化后验收 |
|---|---|---|---|
| G-12 | 在链，`_sanitize_capture_success_claim` 按 receipts、失败账和时间证据替换或删回复分句 | 未写库却宣称已记录、已创建、已删除或已读笔记，部分成功被说成全部成功，已写入但报错时间或目标 | 分别模拟写入失败、部分成功和历史失败后重试成功。回复与本轮逐项回执一致，清楚说明成功和失败的项目，并保留同轮独立问题的答案 |
| G-13 | 在链，`_sanitize_unsupported_echo` 移除或替换不支持的时间或周期说法 | 只做了一次或尚未写入，回复却承诺按请求中的复杂周期重复 | 请求工作日或尚不支持的周期。回复说明系统实际能提供的安排，库中无额外周期，未经同意不降级成一次 |
| G-14 | 在链，`sanitize_cross_reminder_delivery` 在提醒触发轮重写播报 | 同批 A、B 只播 A，或者把未触发的 C 说成到点 | 只触发 A、B，另有未来 C。一次播报涵盖 A、B，C 不被说成到期，保留自然表达 |
| G-15 | 在链，`recent_verbatim` 按近期助手文本跳过相同生成片段 | 助手自然语言跨轮复读 | 闲聊连续数轮避免机械重说。用户明确追问同一事实时仍得到直接答案。另用同一流对象重复解析验证传输去重 |
| G-16 | 条件关闭，`say_covers_delivery`、`conflicts_with_monthly_rule`、`is_redundant_announcement` 和 `excise_redundant_confirmation` 删除播报或确认片段 | 代码已经播过，模型又播一遍，或把每月某日说成每周 | 到点只播一次。创建月度任务的回复正确表达日期规则，同一回复仍保留独立问题的答案 |
| G-17 | 条件关闭，`excise_say_impersonation` 依赖写死为 off 的 `renderer_mode`。逐字删除和 `excise_say_restatements` 依赖写死为 false 的 `renderer_active` | 模型把回执模板当成自己的播报，或同一操作先报一次再换词重报 | 创建后只确认一次。保留用户要求的时间和对象，并保留同轮其他答案 |
| G-18 | 在链，`slot_guard` 的 `apply_value_substitution`、`fill_slots`、`drop_unfillable_clauses` 和括号剥除。切槽提示由工作流注入，执行受槽位模式控制 | 生成内容捏造时间或次数，或者留下裸槽位 | 多提醒、多时区、缺少字段和原话含时间字样时，回复只引用对应回执，字段缺失时清楚追问，无裸槽位 |
| G-19 | 在链，`_parse_messages` → `_sanitize_messages` → `_recover_serialized_content`，对已解码的 content 再提取、拆分或删除 | 模型把内部结构序列化进合法的外层消息，内部独白或结构文本送进微信 | 正常结构只展示公开消息。提醒播报输出嵌套串或无效结构时，正常输出契约可处理失败，内部字段不外露。标准 JSON 解码继续验证 |

### 编排和工具调用之后

编排入口为 `agent_handler` → `PrepareWorkflow.run` → Orchestrator 输出 → 对应处理。提醒工具入口为 `ReminderDetectAgent` → `reminder_tools` → `ReminderService`，批量更新和删除也经过对应服务分支。

| ID | 守卫和触发点 | 原来防什么 | 优化后验收 |
|---|---|---|---|
| G-20 | 在链，`PrepareWorkflow._should_run_reminder_detect` 在 Orchestrator 给出 false 后，以待确认计划和短答复、或问句命中活跃标题来强制路由 | 漏掉「怎么还没提醒我跑步」或上一轮澄清的短答复 | 已有跑步提醒时，追问取得有效状态。闲聊碰巧同词不改提醒，待确认短答复进入对应任务 |
| G-21 | 在链，`_run_reminder_detect` 按原话兑现单项、多项和全部删除的计划 | 模型在「确认」后漏办、办错或只兑现一项 | 确认前零写入，确认后仅执行授权范围且每项一次。「先别」「确认，但只删 A」与无关联短答分别验证 |
| G-22 | 在链，`_run_reminder_detect` 重新读序号或钟点选中候选 | 多条同名、不同时间的任务被选错 | 同名 A、B 和相同钟点冲突各测一次。只有明确的结构化目标被更改，歧义时原记录均保持 |
| G-23 | 在链，`_run_reminder_detect` 和 `combine_day_context_with_clock` 根据原话补时段并生成工具调用 | 「明天提醒我」追问后收到「八点」，日期丢失或上午下午被猜错 | 续答保留之前的日期和事项，歧义时追问，不相关的钟点文本不兑现计划 |
| G-24 | 在链，`reminder_tools._prepare_action_plan` 逐字判断裸确认，依据已关闭或失败计划拦截结构化写入。结构化指纹记账与此分开核查 | 重放确认造成重复写入，或者失败批次被无意整体重跑 | 重送同一确认只执行一次，新的明确请求可执行，部分失败后的重试只处理获授权的项目 |
| G-25 | 在链，`ReminderService.create` 重新按原话分档，清空工具参数、反问或填默认钟点 | 普通待办被变成定时，模糊时间被擅自换成具体值，明确时长被变成无时间待办 | 分测「记得买药」「明天提醒买药」「过一会提醒买药」「20 分钟后提醒买药」。库中有相应待办、澄清或精确时点，回复说明任何已明确授权的假设 |
| G-26 | 在链，`_resolve_trigger_time` 和 `_second_reader_verdict` 从原话另取钟点或时长，对已有参数再选择、改写或拒绝 | 上午下午漂移、A/B 错配、相对时长被模型擅自改为绝对时间 | 同轮两条不同时间、夜里跨日、相对 20 分钟分别验证，库中写入的标题和时间逐项对应。另测「半年后下午三点」漏提取钟点、「半年以后」漏提取时长、「一年后凌晨」未指定钟点，确认编排能保留明确时间并向用户确认缺失信息 |
| G-27 | 在链，`_monthly_parts`、`_unsupported_recurrence_ask` 从原话补月日或拦截不支持频率 | 模型漏掉每月日期、把工作日或复杂重复降级为一次 | 每月 15 日和未给月日分别得到正确规则或澄清，不支持的规则明确告知且无意外写入 |
| G-28 | 在链，`update_by_id` → `_audit_merged_clock` 与 `_second_reader_clock_verdict` 从原话复核并拦截结构化时间更新 | 只改小时却丢分钟或误改周期，或模型用错上午下午 | 用旧任务验证只改小时、只改分钟和同时改标题，断言数据库的变更字段及保留字段 |
| G-29 | 单条修改和删除通过 `_resolve_target_from_snapshot` 解析目标 | 多个活跃提醒时，模型用有效 ID 操作了错误目标 | 用两个同名项和不同任务交叉验证，明确目标只改对应一条，模糊指代先选择确认，另查快照外和其他用户的 ID |
| G-30 | 在链，`filter` → `_action_target_absent` 从原话动词改写零匹配结果 | 用户要修改或删除不存在的目标，助手却按普通查询回答 | 对比「删掉不存在的 A」和「有没有 A」。前者明确未执行，后者报告无匹配，两次均零写入 |
| G-31 | 在链，`PrepareWorkflow._build_reminder_projection` 依据结构化笔记操作重读并裁去原话片段 | 「记笔记」被当作建提醒，或者同轮真正提醒被笔记内容带偏 | 分测只记笔记、笔记正文含「提醒」、同轮另有真实提醒。只按真实意图写各自对象，不吞掉后续子句 |
| G-32 | 在链，`PrepareWorkflow._consume_city_answer` 在模型未选择搜索后，以地点词表从原话合成查询。`_weather_query_missing_city` 对结构化输出中的搜索串做文字判定并阻断搜索 | 无地点时捏造天气，用户补地点后没有完成上一轮查询 | 「明天下雨吗」缺地点先澄清。「我在苏州」继续同一日期的查询，普通聊天提到地名不触发过期任务 |
| G-33 | 在链，`PrepareWorkflow._load_last_note_query` 在模型指定细化上次查询后，以旧原话是否逐字出现在可见历史中决定是否合并 | 用已经脱离当前语境的历史参数查询笔记 | 测上轮查询仍可引用、已脱离语境、原话偶然重复三种情况。仅正确承接范围，歧义时澄清 |
| G-34 | 在链，消息处理器在回复后调用 `open_questions.clear_when_answered`，按三字片段从待确认问题账删除条目 | 已回答的问题继续追问，或者提到同词但未答就被错消账 | 用户复述问题、同义回答、只回答其中一个问题时，分别验证哪些问题仍待确认 |

### 发送与回滚

| ID | 守卫和触发点 | 原来防什么 | 优化后验收 |
|---|---|---|---|
| G-35 | 在链，`agent_handler._send_single_message` 将生成内容与 `turn_sent_contents` 逐字比对后跳过发送，消息处理器在回滚时按已发送内容记账 | 新输入打断部分语音发送，重跑时同一段重复送达 | 第一段发送后模拟新输入；同一逻辑输出不重放，第二条独立请求恰好需要同文时仍能送达。以消息身份验证发送幂等，并验证旧轮未发送片段和锁归属检查 |
| G-36 | 在链，ReminderService.create 在解析结构化时间后，重新从原话抽相对时长，并用标题和原词阻止新建 | 重试时以新的当前时间又建一条相同提醒；相反，相隔多轮同样请求也可能被误当重试 | 同一事件重送只写一次；用户在另一轮明确请求相同的相对时长时按新基准创建一次 |

### 会话与创建

| ID | 守卫和触发点 | 原来防什么 | 优化后验收 |
|---|---|---|---|
| G-37 | `set_reminder_session_state` 在编排之后按裸确认、钟点和候选词表删待确认计划 | 新话题被错当确认，或合法短答丢失上下文 | 分测换话题、否定答复、同义确认、选候选和补钟点，只有明确关联且获得授权的操作才执行 |
| G-38 | `ReminderService._similar_existing_ask` 按标题相似度改写创建结果并识别隐式同意 | 一件事建两条，或两件同名事项被误合并 | 分测同名不同任务、近义同一任务和明确新建第二条。分别核对用户意图、回执和数据库 |
| G-39 | 失败账按工具返回的标题回读原话，抽取片段作为提示上下文标签 | 工具失败缺标题时，模型无法指出哪件事没办成 | 分测有目标、缺目标和多操作部分失败。提示使用逐项工具事实，缺目标时明确缺失 |
| G-40 | 批量事实按序列化内容去重并合并待确认结果，再由 `render_say` 改写送入模型的回执 | 多项确认重复发问、失败数和逐项结果不一致 | 同文不同项、同项重复与部分成功各测一次。互动 Agent 收到原始逐项事实，按实际操作范围作答 |
| G-41 | 提醒上下文经 `fact_renderer.flip_title_person` 改写存储标题的人称 | 生成回复时直接复用标题，导致「我」和「你」指代错误 | 上下文保留原始标题，互动 Agent 按对话角色表述，确认与实际提醒对应 |

### 拆除边界和核对项

- `yielded_message_keys` 需区分同一个流对象被重复解析与两个独立生成对象恰好同文。前者是流协议去重，后者若最终按语义省略，纳入 G-15。链接提取、请求准入、渠道格式转换和只读采样各按其正常职责验证。
- 执行移除前复核各分支的调用者和提示关联。配置、条件关闭分支、弃用函数及测试替身分别标记，避免把存在于源码等同于曾经上线执行。

## 聊天笔记功能

独立笔记 Agent、聊天笔记创建与查询入口及相关提示词已移除。已有笔记数据保留。
