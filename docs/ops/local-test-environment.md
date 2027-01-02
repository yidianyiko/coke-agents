# Isolated Mac test environment

本文涉及的 `scripts/` 命令需要先从内部渠道取得对应的本地运维脚本。

This profile runs a production-shaped Coke text path without connecting to any
production database, Redis instance, OSS bucket, or WeChat account. It is for
real LLM regression and manual product testing on Eva's Mac.

## Safety boundary

The launcher fails closed unless all of these remain true:

- MongoDB binds to `127.0.0.1` on a non-production port (`27018`).
- The database name starts with `coke_local_` (`coke_local_manual`).
- The queue mode is `poll`; no shared Redis is used.
- Admin Viewer binds to `127.0.0.1` only.
- Runtime state and secrets live under ignored `.local-test/`, with the env and
  login files set to mode `0600`.
- Stop only targets PIDs created by this profile and verifies each process
  command before sending `SIGTERM`.

## One-time configuration

From the repository root:

```bash
.venv/bin/python scripts/local_test_stack.py configure
.venv/bin/python scripts/local_test_stack.py doctor
```

`configure` prompts for an OpenRouter test key without echoing it. The key is
written only to `.local-test/env`, which is ignored by git. The default model
is `deepseek/deepseek-v4-flash` through OpenRouter.

The launcher looks for MongoDB 8.0.4 at
`../tools/mongodb-macos-aarch64-8.0.4/bin/mongod`. To use another local MongoDB
8.x binary, add its absolute path as `COKE_LOCAL_MONGOD_BIN` in
`.local-test/env`.

## Start and check

```bash
.venv/bin/python scripts/local_test_stack.py start
.venv/bin/python scripts/local_test_stack.py status
```

The stack contains:

- MongoDB 8.x at `127.0.0.1:27018`, database `coke_local_manual`;
- one real `agent_runner.py` worker using Mongo polling;
- Admin Viewer at <http://127.0.0.1:8097/login>;
- seeded local-only user `测试用户` and character `Coke`.

Admin credentials are generated locally. Open them without copying them into
chat or documentation:

```bash
open .local-test/admin-login.txt
```

## Manual user test

Start the terminal chat:

```bash
.venv/bin/python scripts/local_test_stack.py chat
```

Suggested regression:

1. Send `你好呀，今天过得怎么样？` and confirm it is normal chat, not a Note.
2. Send `最近的感悟是做成事情要天时地利人和。` and confirm the reply
   naturally says it was recorded.
3. Send `明天下午三点提醒我买牛奶。` and confirm the original reminder
   system creates the Todo.
4. Send `记一下：今天我意识到复盘要关注决策质量；明天下午三点提醒我把复盘模板发给团队。`
   and confirm the recording feature saves the Note while the original reminder
   system creates the Todo.
5. Open Admin Viewer to inspect the real conversation flow.

Inspect the latest canonical records separately:

```bash
.venv/bin/python scripts/local_test_stack.py records
```

Run the automated implicit-insight smoke check at any time:

```bash
.venv/bin/python scripts/local_test_stack.py smoke
```

Run the real reminder truth regression after reminder changes:

```bash
.venv/bin/python scripts/reminder_truth_e2e.py
```

This drives the same poll runner through `TerminalTestClient`, prints the raw
user/Coke turns, and asserts the isolated Mongo state after every round. In
particular it checks that an already-empty delete-all returns the authoritative
empty state, and that later bare confirmations do not replay a completed plan.
The stack must already be running; the script never starts or stops services.

Logs are under `.local-test/logs/`.

## Stop or resume

```bash
.venv/bin/python scripts/local_test_stack.py stop
.venv/bin/python scripts/local_test_stack.py start
```

Stopping does not delete the isolated Mongo data, conversation history, or
admin login. `start` is idempotent and reuses them.

## Fidelity and known gaps

| Surface | Local fidelity | Notes |
| --- | --- | --- |
| Text chat, Orchestrator, Chat, PostAnalyze | Real | Uses the repository code and real OpenRouter model calls. |
| Note persistence and idempotency | Real | Writes to isolated MongoDB with production indexes. |
| Original Todo/reminder system | Real | Uses the unchanged ReminderDetect creation path and `reminders` collection. |
| Admin Viewer | Real app, local server | Authentication and Mongo-backed pages are real; Flask's development server is used on loopback. |
| Queue | Production-compatible poll mode | Redis is intentionally inactive because this profile runs the active polling path. |
| Embedding retrieval/writeback | Degraded | No DashScope test key is configured; errors are logged and chat continues. |
| Web search | Degraded | No Bocha test key is configured. Do not treat a guessed weather answer as a search result. |
| Image/voice capture | Not provisioned | Requires separate OSS and media-model test credentials. Missing OSS credentials produce a startup warning; a media attempt fails explicitly and cannot be falsely confirmed. |
| Real WeChat send/receive | Not included | Requires an independent Ecloud test account/instance and callback path. Never point this profile at the production Ecloud account. |

After manual testing, rotate or delete the temporary OpenRouter key.
