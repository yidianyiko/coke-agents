# AGENTS.md

This checkout at `/data/projects/coke-legacy-server` maintains the Coke
production deployment on Tencent Cloud.

For code style, formatting, naming, testing conventions, and commit/PR rules,
see [CONTRIBUTING.md](CONTRIBUTING.md).

## 命名与检查

按 CONTRIBUTING.md 的 Naming Conventions 命名。原型转入长期维护前，清理方案代号、开发阶段编号和临时名称，连同测试、日志和当前文档一起检查。审查持久化字段和外部协议兼容性。Agent Runtime 负责回合执行，Main Agent 做决策，PersonaRenderer 负责表达。

## Commands

- `python3 tools/check_naming.py` 检查 Python 路径和临时标识符。
- `ruff check --select N src tools tests evals` 检查 Python 命名格式。

## 观察点纪律（2026-08-13，一晚上撞了五次）

**断言"某条路执行过"之前，先证明你的观察点在那条路上**——打印一次
"如果我在正确的地方就一定会看到"的东西自证（条数、SHA、库名、类型名）。

同一族的五种长相，每一种都是"我以为的那条路根本没被执行/执行在别处"：

| 长相 | 自证方式 |
|---|---|
| 库不可用被当成"库没读出来" | 三态分开：ok / empty / unavailable，降级朝安全走 |
| 没匹配到被当成"确认不存在" | 出口上分开："我没找到" ≠ "已经不存在" |
| 代码里加了索引、库里没有 | 建完立刻 `index_information()` 打出来看 |
| 脚本"跑成功了"，跑在另一个库 | **成功日志不是坐标，数字才是**：先打条数自证目标库 |
| 日志打了、`caplog` 收不到 ★ | `util.log_util` 的 `basicConfig(force=True)` 会摘掉 caplog 的 handler——写日志断言时**自挂 handler**收 record |

★ 最坏的一档：前四种至少还能被观测到；**观察器坏掉时，你连"没发生"都
看不见——它把红安静地显示成绿**。这也是"钉先红"的硬理由：种回旧码让它
红一次，**同时验证了钉子本身是活的**——不是仪式，是自检。

## Production Runtime

- Connect with `ssh tencent-ecs` as `ubuntu`. The live application directory is
  `/home/ubuntu/coke` and its `.venv` uses Python 3.11.
- PM2 runs `coke-agent`, `ecloud-input`, `ecloud-output`, and `coke-admin-viewer`.
- Application logs are in `/home/ubuntu/coke/logs/`. For WeChat troubleshooting,
  check `ecloud-input-error.log`, `agent-error.log`, and `ecloud-output-error.log`.
  PM2 `online` confirms process liveness. Verify incoming callbacks and outgoing
  Ecloud API results to assess message flow.
- The Ecloud webhook listens on TCP 8080 and handles `POST /message`.
- Docker runs `coke-mongodb` and `coke-redis`. The production MongoDB database is
  `mymongo`. Use field-scoped queries and avoid broad `$where` scans.
- Ecloud credentials and WID are resolved from environment variables referenced
  by `conf/config.json`. Keep secret values in `.env` and out of git, docs, and chat.

## Operating Rules For This Repository

- Treat this repo as a legacy production maintenance line, separate from the
  modern `/data/projects/coke` mainline.
- Do not merge current Coke mainline into this repo unless explicitly asked.
- Keep fixes small and production-scoped. Prefer targeted patches over
  architecture changes.
- **Clean up obsolete code after every refactor or optimization**: in the same
  change (not "later"), delete unreferenced files, dead prompt templates,
  stale schema notes, unused helpers/imports, and outdated tests left behind
  by the change. Verify zero remaining references via `rg` and run the
  affected tests before committing.
- Before touching the server, inspect local changes, then inspect live PM2
  state. Do not edit server files directly unless the user explicitly asks for
  a server-side change.

## Branch & Remote Strategy (2026-12-30 rebuild)

- `rebuild/reminder-stepwise` 是当前迭代分支：自旧主线
  `legacy/main-pre-rebuild`（原 `main`，`c841529`）起步，
  `a7a4d03` 对齐腾讯服务器快照，`1792304` 完成安全脱敏，`ae40bfd` 删除被
  扫描标记的测试文件。后续提醒系统优化在此分支上小步推进：先给旧提醒工具链
  建行为基线，再依次收敛工具层、编排/确认层、dispatcher 与渠道结算；
  其他功能后置。先把提醒系统做完，不要再一次性跨层大改。
- `main` 是与 stepwise 尖端同树的无父单提交分支（由原 clean 分支更名而来），
  **将来只推 `main` 到新 remote `public`（`yidianyiko/coke-agents`）**。
  stepwise 再有提交时，先用 `commit-tree` 从其新树重建无父提交并更新本地
  `main` 再推送（远端旧 `public/main` 历史不同，推送需 force）；不要把
  stepwise、`legacy/main-pre-rebuild` 或 `coke-agents` 的历史带过去。
- `legacy/main-pre-rebuild`（`c841529`）仅作本地 preservation，仍跟踪旧
  `origin/main`，不推送到新 remote。
- `coke-agents`（`e83eb8a`）仅作归档参考：包含此前跨层重构的完整尝试，
  不部署、不推送；其中经验以借鉴代码片段和测试为限，不整分支合入。
- 旧 remote 均为 private 仓库，其历史中留有已过期的演示签名 URL 替换前版本
  及已删除文件的旧密钥痕迹；该风险在旧 remote 内接受。目标是新 remote 的
  干净分支零生产字面密钥：`conf/config.json` 一律 `${ENV}` 占位符，
  演示代码不得硬编码签名 URL，真实值只放 `.env`（已 gitignore）。

## Project Overview & Tech Stack

Coke uses its own Agent Runtime with DeepSeek, MongoDB, optional Redis and channel adapters.

## Project Structure & Core Directories

- `src/agent/runner/` handles messages, background reminders and worker startup.
- `src/agent/runtime/` coordinates turns, task execution and persona rendering.
- `src/agent/tools/` implements tools, including reminder operations.
- `src/connector/` handles channel protocols, input and output.
- `src/dao/`, `src/entity/` and `src/conf/` provide storage, data models and configuration.
- `evals/` runs model evaluations. `tests/` contains automated tests.

## Setup & Run Commands

- Create virtual environment and install dependencies:
  `python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`
- Local standalone run: `bash agent/runner/agent_start.sh [--force-clean]`.
  It loads `.env`, clears expired locks (`--force-clean` clears all locks, including active ones), and tails `agent/runner/agent.log`.
  Production uses PM2. The local script sets `env=aliyun`, `DISABLE_DAILY_AGENTS=true`, and `DISABLE_BACKGROUND_AGENTS=false` before loading `.env`.
- Maintenance scripts under `scripts/` build their DB connection from `CONF["mongodb"]`; check the target database before running any script that deletes or cancels.

## Architecture

### Agent Runtime

`coke-agent` is the PM2 process. Its message handler constructs
`AgentRuntimeService` via `build_agent_runtime_service`. User messages,
reminders and proactive turns enter through `run_turn_compat`. The Main Agent
decides whether to delegate to reminder or research agents, reply or hold.
`PersonaRenderer` renders reply directives. The runtime checks for stale turns
and writes segments to the outbox. A channel worker handles external delivery.

**Process model:** `src/agent/runner/agent_runner.py` starts N message workers (`AGENT_WORKERS`), one background loop, and the WhatsApp channel in one asyncio process. Each worker pulls from `inputmessages` through `MessageAcquirer` (`message_processor.py`). The queue is Mongo polling by default; `queue_mode: "redis"` in config (or `COKE_QUEUE_MODE`) switches to a Redis stream. The WeChat connectors (`ecloud-input` gunicorn app, `ecloud-output` worker) are separate PM2 processes. They hand work to the agent through the Mongo collections, and `ecloud-input` also publishes to the Redis stream when Redis mode is on.

### MongoDB Collections

`inputmessages`, `outputmessages`, `users`, `conversations`, `relations`, `embeddings`, `reminders`, `reminders_archive`, `locks`, `orders`, `usage_records`, `model_confusion_events`

**Schema differs per deployment.** `dao/reminder_dao.py` uses the old schema (`user_id`, `status`, `next_trigger_time`). A database seeded by newer mainline code can instead have `owner_user_id`, `lifecycle_state`, `next_fire_at`. Confirm which one you are connected to before any reminder mutation.

**GTD Support (P0):**
- `reminders` collection supports GTD-style task collection
- `list_id` field: defaults to "inbox", supports task organization
- `next_trigger_time` field: can be `None` for tasks without specific time

### Access Control (Gate System)

Platform-agnostic access control where users must provide valid order numbers to use the service.
- Config: `conf/config.json` (`access_control.enabled`, `platforms`, `deny_message`, `expire_message`, `success_message`)
- Orders stored in `orders` collection (`order_no`, `expire_time`, `bound_user_id`), bound 1:1 to users
- User access state stored in `users.access` (`order_no`, `granted_at`, `expire_time`)
- Admin user (configured via `admin_user_id`) is exempt

### Ecloud Group Chat Support

Configured via `conf/config.json` (`ecloud.group_chat`):
- Reply modes: `whitelist: "all"`, `others: "mention_only"`
- Message types: `80001` (group text), `80002` (group image), `80004` (group voice), `80014` (group reference/quote)

### WhatsApp 渠道（Evolution API）

部署步骤见 `docs/whatsapp-deploy.md`。支持文本、图片、语音双向。语音靠 **ffmpeg**
在两个方向各转一次码：入口 ogg/opus → wav → SenseVoice ASR；出口 MiniMax 的
裸 PCM → ogg/opus（微信出口仍是 `pcm_to_silk`，见 `agent/tool/voice.audio_format_for_platform`）。
没装 ffmpeg 时不崩：出口降级成文本，入口丢弃并记日志。

```
Evolution API ──webhook──▶ WebhookServer ──▶ EvolutionAdapter.to_standard
                                                    │
                                      WhatsAppIngestor.ingest
                                                    ▼
                                             inputmessages
                                                    │
                              MessageAcquirer（本来就是多平台的）
                                                    ▼
                                    三阶段 workflow → outputmessages
                                                    │
                                WhatsAppOutputWorker.handle_once
                                                    ▼
                                 Evolution API ──▶ 用户手机
```

- `connector/adapters/whatsapp/`：**协议层**（Evolution / Meta Cloud API 客户端）
- `connector/whatsapp/`：**接线层**（入口 ingestor、出口 worker、装配），
  对照 `connector/ecloud/` 里 ecloud_input + ecloud_output 那一对

**加新平台时必踩的四个静默坑**（都不报错，只是安静地不工作）：

| 坑 | 位置 | 长相 |
|---|---|---|
| 模块级 `platform` 全局 | 曾在 agent_handler / agent_background_handler | 打断检测拿错平台去查，永远查空 → 打断功能静默关闭 |
| 角色没绑 `platforms.<平台>` | `message_processor.py`（`character.get("platforms", {})` 检查处） | 只留一行 warning，消息 pending 到过期 |
| 出口没有对应 worker | `ecloud_output.py` 查询里写死 `platform: "wechat"` | 回复写进库后永远 pending |
| prompt 写死 `[platforms][wechat][nickname]` | `chat_taskprompt.py` 全部 | 她把用户叫成"用户"、自己叫"角色" |

第四条现在由 `context.fill_identity_defaults()` 兜住：缺 wechat 槽位时把
当前会话平台的身份镜像进去，线上 prompt 一个字不用改。**但 prompt 正文
里的"通过微信"字样仍是写死的**——她可能会对 WhatsApp 用户说"微信"。

### Async/Concurrency Patterns

- Full async pipeline using `asyncio` with `agent.arun()` for LLM calls
- Distributed locks via `LockManager` with `acquire_lock_async()`
- Optimistic locking with safe lock release (only release own locks)
- Message interruption detection between workflow phases

## Configuration

- Secrets in `.env` file (DEEPSEEK_API_KEY, DASHSCOPE_API_KEY, BOCHA_API_KEY, etc.)
- Runtime config in `conf/config.json`. `${VAR}` and `${VAR:default}` placeholders are expanded from the environment by `conf/config.py`; `COKE_MONGODB_*`, `COKE_REDIS_*`, `COKE_QUEUE_MODE` and `COKE_DEFAULT_CHARACTER_ALIAS` override it at process level without editing the file
- Production PM2 uses `ecosystem.config.json` (`env=aliyun`, `DISABLE_DAILY_AGENTS=true`). The `DISABLE_*` variables are set there and in `agent_start.sh`; this tree has no Python reader for them

## Key Documentation

- `CONTRIBUTING.md`: code style, formatting, naming, testing, and commit/PR conventions
- `docs/architecture/detailed_architecture_analysis.md`: Comprehensive architecture document (v2.7)
- `docs/architecture/agent-prompt.md`: Agent prompt specification and standards
- `docs/lessons.md`: dated lessons from past incidents; skim before touching reminder or retrieval code
- `docs/ops/`: deploy, local isolated test stack, and the 2026-11-12 migration notes
