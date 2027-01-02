# Coke Independent Product Experience and Quality Audit

- Date: 2027-01-01
- Checkout: `/data/projects/coke-agents`, branch `rebuild/reminder-stepwise`, HEAD `852b0b7`
- Auditor role: independent product quality lead (product manager, user researcher, test engineer, system architect perspectives)
- Scope honored: audit and verification only. **No product code was modified.** No production data was touched; no messages were sent to real users. All reproductions ran in-memory (fake DAOs) or against local deterministic utilities — no MongoDB, no LLM calls.
- Reproduction asset: run `PYTHONPATH=src python3 audit/reproduce_findings.py` from the repository root. The original run recorded **11/11 checks CONFIRMED-BUG**. After manual completion was removed, its old calls were retired from the script. The current F6 regression checks that both old entry points reject `complete` and preserve the next occurrence. [Current reproduction script](/data/projects/coke-agents/audit/reproduce_findings.py) · [Current F6 regression](/data/projects/coke-agents/audit/verify_product_journeys.py:261)

Evidence classes used throughout (do not conflate):

| Label | Meaning |
|---|---|
| **Reproduced** | Deterministic script executed this session printed the faulty behavior |
| **Code path** | Termination-to-symptom chain traced in source; not executed end-to-end |
| **Design dispute** | Code does what its authors intended; the product semantics themselves are challenged |
| **Hypothesis** | Plausible risk not yet verified; explicitly not presented as fact |

---

## 1. Overall product assessment

Coke is a chat companion ("accountability partner") reachable over WeChat (Ecloud) and WhatsApp (Evolution API), with reminders/recurrence, proactive check-ins, long-term memory (relation summaries + embedding store), voice/photo, web lookup, and an order-number access gate. The architecture intent — Main Agent decides, runtime enforces, PersonaRenderer speaks — is sound, and several safety mechanisms are genuinely good: snapshot-bound reminder identity (the model may only act on IDs it was shown this turn), exact-set binding for bulk delete, optimistic locking on messages, and a fact-envelope concept designed to stop the bot claiming work it did not do.

**Would I, as a real user, trust it with important matters long-term? No — not yet for reminders, cautiously yes for low-stakes conversation.** The core promise of a reminder product is "say what it did, and actually do it, and tell me if it failed." This audit found verified breaks in both directions:

- The bot can **do the work and report it as undone/no-op** (Finding F1: successful update/delete/complete produces facts saying `empty`/no items).
- The bot can **consume a reminder and report delivery while the message never reaches the user** (F2: settlement happens on outbox insert, before channel receipt, with no retry or alert on channel failure).
- The proactive check-in system can **silently never fire** while looking normally configured (F3), and can also **fire at 1 a.m.** when it does fire via the legacy time format.
- Several everyday utterances map to silently wrong semantics (F6 complete-kills-a-series, F7 monthly-on-the-31st skips five months a year, F10 monthly-without-a-day depends on LLM retry luck).

None of these require exotic inputs. They are reachable from ordinary sentences: "把喝水提醒改个名", "每天提醒我喝水，今天喝完了", "每月31号提醒我还信用卡", a greeting followed quickly by an order number, or any reminder whose channel send fails. Logs stay clean, unit tests are largely green (see §7: related subset 50 passed), and the latest eval report shows `complete: true, error_count: 0` — this is precisely the "working normally while doing the wrong thing" failure mode the audit was asked to hunt.

The encouraging news: the failures are concentrated in a small number of seams (fact-envelope contract drift, settlement-before-receipt, dual time semantics, prompt-only invariants). They are fixable without redesigning the product. Until F1–F5 are fixed, expanding the user base is not recommended (§8).

### Answers to the six core questions

1. **Long-term use?** For casual companionship, plausibly yes — warmth, memory and proactive check-ins are the product's charm. For anything the user depends on, no: the reminder failures above are silent, so the user cannot compensate by being careful.
2. **Trust with important matters?** No. Trust requires observable failure. Today the dominant failure mode is silence (zombie futures, consumed reminders, retry storms in logs only).
3. **Looks normal, actually wrong?** F1, F2, F3, F5, F7, F8 — detailed below.
4. **Against natural habits?** "今天做完了" should not kill a daily series; "一分钟后叫我" should not be refused; an order number sent right after "在吗" should not be consumed and discarded; "每月31号" should not mean "only in months that have one" without being told.
5. **Overlooked by team and tests?** The service→facts round trip, channel-receipt settlement, prompt-format vs parser mismatch, DST-gap times, gate burst aggregation, snapshot-unavailable-as-empty, and generation-failure retry caps (§7).
6. **10,000 users tomorrow?** The single sequential background loop (§5, S7): one 1-second tick processes due reminders and at most one proactive conversation, each costing seconds of LLM generation, and permanently-failing reminders retry every tick at the head of a limit-100 oldest-first queue. First visible symptom: reminders firing minutes-to-never late at peak hours while logs show a busy-but-"healthy" loop.

---

## 2. Product model built independently (Phase 1)

Before reading existing tests, the product was modeled from entry points, prompts, config and specs:

- **Promise:** "Entrust me with your plans; I will remind you, check in, and remember you." Onboarding explicitly sells planned reminders, everyday reminders, process check-ins, and read-only browsing.
- **Natural user expectations** (even if unwritten): (a) what the bot says it did matches state; (b) a failed send/change is surfaced; (c) "done today" ≠ "never again"; (d) times echo back faithfully, including across travel/DST; (e) corrections and bursts of messages are handled as a bundle; (f) nothing impersonates or leaks across group members; (g) quiet hours are respected; (h) the bot asks when ambiguous instead of guessing destructively.
- **Trust-destroying events:** a missed important reminder with a confident "收到"; a reminder appearing/disappearing without explanation; being told a successful change failed (leading to duplicate retries); night-time proactive spam after asking for quiet.

Phases 2–3 then constructed long-lived user journeys (busy plan-changer, vague/bursty speaker, voice user, traveler, group member, heavy reminder user, companion user, AI-naive user) and traced each promise through Main Agent → reminder subagent → service → DAO → fact envelope → PersonaRenderer → outbox → channel worker → settlement. Phase 4 examined cross-module seams; Phase 5 cross-checked the test/eval system last.

---

## 3. Top findings (ranked by user impact)

### F1 — Bot does the work, then reports it as empty/no-op (fact-envelope contract drift)

- **Evidence: Reproduced.** `audit/reproduce_findings.py` F1.
- **User scenario:** Anyone who renames/moves, deletes, or completes a reminder.
- **Expectation:** "改好了/删掉了" matching DB state.
- **Actual:** `RRuleReminderService` returns singular fields (`reminder_id`, `title`, `status="updated"|"deleted"|"completed"`, `deleted_count`/`completed_count`) — see [`rrule_service.py:354`](/data/projects/coke-agents/src/agent/tools/reminder/rrule_service.py:354), [`rrule_service.py:443`](/data/projects/coke-agents/src/agent/tools/reminder/rrule_service.py:443), [`rrule_service.py:465`](/data/projects/coke-agents/src/agent/tools/reminder/rrule_service.py:465). The fact mapper instead reads legacy plural shapes (`updated_reminders`/`updated_count`, `deleted_reminders`, `completed_reminders`) at [`fact_envelope.py:615`](/data/projects/coke-agents/src/agent/services/fact_envelope.py:615), [`fact_envelope.py:638`](/data/projects/coke-agents/src/agent/services/fact_envelope.py:638), [`fact_envelope.py:695`](/data/projects/coke-agents/src/agent/services/fact_envelope.py:695). Reproduced output: update `ok=True` → facts `status="empty", affected=0`; delete/complete `ok=True` → `affected=1` with **zero items**, which `validate_facts` itself flags as a contract violation (`delete/ok affected=1 但 items 为空`).
- **Impact:** Main Agent receives a succeeded TaskReport whose facts say nothing happened (and the reminder subagent's own summary text is dropped when envelope facts exist). User-visible result is LLM-dependent: denial ("没找到，没改成") after a successful change, or silence. Users then re-issue the command, creating confusion and duplicates. This is the exact "say ≠ do" failure the envelope was built to prevent.
- **Root cause:** producer/consumer shape divergence after the RRULE service rewrite; legacy shapes still fed by tests (see §7).
- **Blind spot:** `validate_facts` ([`fact_envelope.py:142`](/data/projects/coke-agents/src/agent/services/fact_envelope.py:142)) and `shadow_check_reminders` ([`fact_envelope.py:783`](/data/projects/coke-agents/src/agent/services/fact_envelope.py:783)) are **never called anywhere in `src/`** (grep, this session). The contract checker exists but is dead code; nothing fails closed.
- **Fix:** make the mapper consume the current service shapes (singular fields exist — title/next_trigger_time/reminder_id are all present); wire `validate_facts` at the facts boundary with alerting on violation; add a round-trip test service→facts→renderer for every action. **Severity: P0** (trust-core, every update/delete/complete).

### F2 — Reminder is settled (completed/rescheduled) before the channel ever delivers it

- **Evidence: Code path** (chain traced; end-to-end execution not run — no local MongoDB, see Limitations).
- **User scenario:** One-time reminder "下午3点面试" fires; generation succeeds; Ecloud/Evolution send rejects or times out.
- **Expectation:** The reminder is retried or the failure is surfaced; it is not marked done.
- **Actual:** `handle_message` returns outbox-inserted `outputmessages` (status `pending`) as `resp_messages`; [`agent_background_handler.py:912`](/data/projects/coke-agents/src/agent/runner/agent_background_handler.py:912) (and group path `:1042`) immediately calls `_handle_reminder_completion` ([`:1086`](/data/projects/coke-agents/src/agent/runner/agent_background_handler.py:1086)), which marks triggered then completes one-time reminders or advances recurring ones. The channel workers run later and independently: Ecloud marks `failed` on non-`1000` codes with no retry ([`ecloud_output.py:127`](/data/projects/coke-agents/src/connector/ecloud/ecloud_output.py:127)); WhatsApp `_finish(..., "failed")` likewise has no retry/requeue ([`whatsapp_output.py:79`](/data/projects/coke-agents/src/connector/whatsapp/whatsapp_output.py:79)). "Accepted into Mongo" is conflated with "delivered to the user's phone" at settlement time — precisely the three-observation-points distinction the eval README itself warns about.
- **Impact:** Silently lost reminders — the worst failure for this product category. Recurring reminders additionally skip the missed occurrence forever.
- **Blind spot:** Eval outbox simulates acceptance by design ("模型评测的 outbox 模拟接受；渠道故障看上面的独立测试"). The independent integration test encodes receipt-gated settlement semantics that production does not implement (§7) — assurance is circular.
- **Fix:** settle on channel receipt (gate completion/reschedule on `accepted`/`handled`), with bounded retry + dead-letter alerting on `failed`. **Severity: P0.**

### F3 — Proactive check-ins: prompt-compliant times never fire; legacy-format times ignore quiet hours

- **Evidence: Reproduced** (F3 in repro asset).
- **User scenario:** User says "晚点提醒我跟进一下" / a task is left mid-way; PostAnalyze schedules a `FutureResponse`.
- **Expectation:** A check-in arrives at the promised quiet-hours-respecting time.
- **Actual (both directions broken):**
  1. The prompt instructs `FutureResponseTime` in `YYYY-MM-DD HH:MM` first (chat_taskprompt), but the only parser used is `str2timestamp` ([`time_util.py:148`](/data/projects/coke-agents/src/util/time_util.py:148)) whose sole format is Chinese `"%Y年%m月%d日%H时%M分"`. Reproduced: `str2timestamp("2027-01-02 01:00") = None`. `_handle_future_response` ([`post_analyze_workflow.py:204`](/data/projects/coke-agents/src/agent/workflows/post_analyze_workflow.py:204), parse at `:263`) stores `timestamp=None` with `action` set and `status="pending"` — a zombie that the dispatcher query (numeric timestamp range, [`agent_background_handler.py:278`](/data/projects/coke-agents/src/agent/runner/agent_background_handler.py:278)) can never match, and whose non-null `action` also blocks random proactive messages. No warning distinguishes parse failure.
  2. When the LLM happens to emit the Chinese format, reproduced: a 01:00 quiet-hour time is stored as a valid future timestamp. Quiet hours exist only as prompt text (and inconsistently: 22:00–05:00 in one line, 22:00–08:00 in the guidelines).
- **Fix:** parse both formats (one canonical parser, shared with the reminder path); reject/log `None` parses instead of storing pending zombies; enforce quiet hours and `timestamp > now` in code, clamping or expiring deterministically. **Severity: P1.**

### F4 — Access gate consumes legitimate bursts and sentence-form order numbers

- **Evidence: Reproduced** (F4) + Code path for consumption.
- **User scenario:** New/expired user sends "在吗" then immediately the order number (natural burst), or "我的订单号是 ABC123".
- **Expectation:** The valid order in the burst activates service.
- **Actual:** The dispatcher presents only `input_messages[0]` as the order number ([`message_processor.py:353`](/data/projects/coke-agents/src/agent/runner/message_processor.py:353)); the gate compares the **entire stripped message** to order numbers. Reproduced: burst `[greeting, ORDER123]` → first message yields `gate_denied` while the second alone yields `gate_success`; sentence form → denied. Worse, the denied/expired path finalizes the **whole aggregated batch as handled**, consuming the order message — the user must discover they need to re-send the code alone. Related code-path issue: background reminders/proactive turns never consult the gate, so once enabled, expired users keep receiving reminders (cost + annoyance) — or, if that is intended grandfathering, it is undocumented.
- **Caveat:** `access_control` is currently disabled in `config.json` (all platforms false), so this is dormant in the shipped config. It becomes P1 the moment the gate is enabled.
- **Fix:** scan the aggregated batch for an order-shaped token; keep deny from consuming activation attempts. **Severity: P1 when enabled (P2 latent today).**

### F5 — Failing reminder generations retry forever, every second, at the head of the queue

- **Evidence: Code path.**
- **User scenario:** LLM returns empty/blocked/crashes for a due reminder (content block, provider outage, malformed generation).
- **Expectation:** Bounded retries with backoff, then a visible failure/dead-letter.
- **Actual:** Empty/blocked paths return without completion ([`agent_background_handler.py:903`](/data/projects/coke-agents/src/agent/runner/agent_background_handler.py:903)), leaving the reminder `active`; the background loop ticks every ~1s (`run_background_agent` sleep 1) and re-attempts immediately — no attempt counter, backoff, or cap exists on the reminder ( `triggered_count` only increments on success via `mark_as_triggered`). `find_pending_reminders` returns the 100 oldest due reminders ([`reminder_dao.py:103`](/data/projects/coke-agents/src/dao/reminder_dao.py:103), limit `:131`): 100 permanently-failing reminders permanently starve every newer reminder behind them. This is also a cost-amplification loop (an LLM call per second per failing reminder).
- **Fix:** attempt budget + exponential backoff + dead-letter state with user-visible notice; fetch beyond failures (e.g., exclude backed-off rows from the head window). **Severity: P1.**

### F6 — "Done today" permanently kills recurring reminders; there is no skip-today

- **Evidence: Reproduced** (F6) + **Design dispute**.
- **User scenario:** Daily "喝水" reminder fires; user replies "喝完了" meaning *today*.
- **Expectation:** Today satisfied; tomorrow still fires.
- **Actual:** Only `complete` exists; reproduced: completing a `FREQ=DAILY` reminder sets `status="completed"` with the RRULE retained but inert (dispatcher only returns `active`). The snapshot text warns the *model* ("完成之后它以后都不再响"), but the user never agreed to that semantics, and no `skip next occurrence` action exists for the model to choose instead. The symmetric error (user meaning "never again" getting a mere deferral) is equally unhandled.
- **Fix:** add explicit skip-next-occurrence (advance `next_trigger_time`, count today's instance done) and make Main disambiguate complete-vs-skip for recurring targets. **Severity: P1 (habit-breaking).**

### F7 — "每月31号" silently skips five months a year; Feb-29 yearly means every four years

- **Evidence: Reproduced** (F7) — and enshrined in tests (§7).
- **Actual:** RFC 5545 `BYMONTHDAY=31` has no February/April/June/September/November occurrence; reproduced next after 2027-01-31 is 2027-03-31. No warning is surfaced to the user that short months are skipped. Meanwhile the legacy `recurrence.month_day` semantics documented in `tests/README.md` *clamp* to the last day of short months — so the same user sentence means different things depending on which storage generation the document belongs to.
- **Fix:** decide one product semantics (recommend clamp-to-month-end with the original day restored next month, matching legacy behavior and user intent); at minimum warn in the confirmation ("2月没有31号，当月会跳过/改到28号？"). **Severity: P2** (P1 for finance/health anniversaries).

### F8 — Database failure is presented to the model as "you have no reminders"

- **Evidence: Reproduced** (F8).
- **Actual:** `_format_snapshot_summary` ([`factory.py:207`](/data/projects/coke-agents/src/agent/runtime/factory.py:207)) catches all DAO exceptions and returns the identical string `"empty (0 items)"` as genuine emptiness (reproduced byte-identical). During a Mongo blip, the reminder subagent is told the user has no reminders — violating the project's own observation-point discipline (ok / empty / unavailable must be three states). Delete/update refreshes fail safe (exception → outcome_unknown), but read/list answers become confident falsehoods.
- **Fix:** three-state snapshot text (`unavailable: <reason>`), and forbid list-answers from the snapshot on the unavailable path. **Severity: P2.**

### F9 — Timezone edges silently shift or silently default

- **Evidence: Reproduced** (F9, F9b).
- **Actual:** (a) Nonexistent DST-gap wall times: 2027-03-14 02:30 America/New_York localizes to 03:30 EDT (reproduced) with no gap/ambiguity flag in the created fact — the tool's `next_occurrences` honestly shows 03:30, but nothing forces Main/Renderer to echo that instead of the user's 02:30. (b) Invalid stored/custom timezone silently resolves to `Asia/Shanghai` ([`timezone_util.py:75`](/data/projects/coke-agents/src/util/timezone_util.py:75)) — a Berlin user with a corrupt/missing tz gets Shanghai-time reminders with no notice. (c) Offset input with minutes (`UTC+5:30`, i.e. India/Nepal/Iran users) is rejected as unusable; whole-hour offsets map to `Etc/GMT±n`, which has no DST — contradicting the module's own rationale for rejecting offsets. Travel itself is otherwise handled (rebase on explicit tz change; relative reminders correctly stay absolute), but detection of travel depends entirely on the LLM choosing to call `set_user_timezone`.
- **Fix:** flag gap/ambiguous local times in create facts and require read-back; surface tz fallback instead of defaulting silently; accept minute offsets by mapping to real IANA zones where possible or ask with examples. **Severity: P2.**

### F10 — "每月提醒我" (no day given): three layers, three answers

- **Evidence: Reproduced** (service rejects) + Code path (prompt/envelope).
- **Actual:** The reminder subagent prompt says default to today's day-of-month and state it clearly; the service rejects `FREQ=MONTHLY` without `BYMONTHDAY/BYDAY` (`missing_month_day`, reproduced); the fact envelope separately defines a `missing_month_day` noop (ask-the-user semantics). Whether the user gets "默认每月15号" or a clarification question depends on whether the LLM retries with an invented day after the tool error — nondeterministic behavior at a trust-critical point, and if the retry happens, the assumed day depends on the model honoring a prompt rule.
- **Fix:** pick one semantics in code (recommend: service defaults the day deterministically from `dtstart` and stamps `assumed_from` into facts — the envelope already has an `assumed:` scope concept for creates). **Severity: P2.**

### F11 — Inbox (untimed) tasks are confirmed like timed reminders but never fire

- **Evidence: Reproduced** (F11).
- **Actual:** `create(time_kind="inbox")` returns `ok=True, status="created"` with `next_trigger_time=None`; its fact is `status="ok"` with `when=None`. A user who said "提醒我买牛奶" (no time) can receive a success confirmation with no enforced disclosure that nothing will ever trigger. GTD inbox is a legitimate feature; conflating its confirmation with a scheduled reminder is the flaw.
- **Fix:** distinct user-facing wording enforced via facts (`when_kind` + must-mention "还没定时间，不会响"), and a prompt to schedule it. **Severity: P2.**

### F12 — Rollback/stale turns: writes persist invisibly; partial replies already sent stay sent

- **Evidence: Code path** (finalizer docstring in `message_processor.py` itself admits rollback "cannot undo reminder side effects that already completed").
- **User scenario:** User sends "提醒我3点开会", then immediately "改到4点" while the first turn is still generating.
- **Actual:** The reminder subagent may create the 3pm reminder; the runtime then detects the newer event, rolls back the *reply*, and the user is told nothing about the 3pm reminder that now exists ("ghost reminder" discovered later via snapshot/list). Symmetrically, service streaming writes segments to the outbox one-by-one as rendered; a mid-stream stale detection leaves earlier segments already persisted/deliverable while the turn outcome is rollback — the user receives a partial answer to a superseded turn.
- **Blind spot:** Runtime tests assert the first segment *is* written in the stale scenario — i.e., partial delivery is currently the tested semantics (§7).
- **Fix:** disclose already-applied effects in the next turn's directive ("刚才那条3点的已经建了，我按你新消息处理…"), or stage writes until commit gate passes. Disclosure is the smaller fix. **Severity: P2.**

### F13 — Undo restores reminders verbatim, including already-past trigger times

- **Evidence: Code path** (`restore_archived` copies the document; `restore_latest_undo` picks latest in a 600s window, across all of the user's conversations).
- **Actual:** Undoing a delete 9 minutes later resurrects the reminder with its original `next_trigger_time` — if that moment has passed, it fires on the next poll (~instantly, mid-whatever-conversation, with stale context). Undoing a completion similarly restores `prior_status` with the old next time. There is no re-anchoring or user confirmation of "this will fire now".
- **Fix:** on restore, if `next_trigger_time <= now`, either re-anchor to the next rule occurrence or surface "已恢复，将立即提醒一次" in facts. **Severity: P2/P3.**

### F14 — "一分钟后叫我" is refused (3-minute minimum)

- **Evidence: Reproduced** (F14). **Design dispute.** The service rejects delays <180s with instructions for the model to explain and re-ask. A one-minute reminder is among the most natural utterances for this product class; refusing it (when the architecture can trivially support it) trades a real user need for an anti-spam heuristic whose rationale (background poll granularity?) no longer holds at a 1s tick. Recommend lowering to ~10s or removing, with the poll interval as the honest floor. **Severity: P3.**

### Secondary observations (code-path / hypothesis — not in top 10)

- **Zombie windows:** input messages older than `MAX_HANDLE_AGE` (12h, [`message_processor.py:45`](/data/projects/coke-agents/src/agent/runner/message_processor.py:45)) are never acquired and never marked failed — they sit `pending` forever. Future proactive items older than 30 minutes at dispatch time are never matched nor cleared (see F3); one conversation per tick (`conversations[0]`, [`agent_background_handler.py:290`](/data/projects/coke-agents/src/agent/runner/agent_background_handler.py:290)) caps proactive throughput.
- **Group-chat stale detection is sender-scoped:** interruption checks poll only the top sender's pending messages (`read_all_inputmessages` filters `from_user`), so member B's mid-turn correction in a shared group does not interrupt/supersede member A's turn. **Hypothesis** for memory pollution: PostAnalyze memory writes target the session user's relation while summarizing group traffic that may describe other members — needs a dedicated group-memory test before claiming.
- **Ecloud output worker fragility:** the exception path references `message` which may be unbound if `find_one` itself raised, and `run_ecloud_output` has no per-iteration guard (unlike the WhatsApp worker) — a persistent DB error can kill the worker task/process instead of logging-and-continuing. Also `find_one` without sort gives no ordering guarantee across segments.
- **Proactive random cadence** (`now % 5338 == 0` against a ~1s+work tick) is alignment-dependent and can skip its second; low user impact, noted for completeness.
- **Renderer has no post-render fact check:** `must_not_claim` is prompt-level only. Combined with F1, nothing in code prevents a rendered "已删除" (or "失败了") that contradicts DB state. A cheap rendered-text guard for write confirmations would close the loop.

---

## 4. Product design flaws (wrong even if the code runs as designed)

1. **Complete-vs-skip conflation (F6)** and **inbox-as-reminder confirmation (F11)** — the vocabulary offered to users ("完成") does not match the mental models users bring ("今天做完了").
2. **Two reminder semantics by generation (F7/F10):** legacy clamp-to-month-end vs RRULE skip; prompt-default vs service-reject vs envelope-ask for missing days. Users experience one product; the system has three.
3. **Two scheduling systems (RRULE reminders vs FutureResponse proactive)** with different parsers, caps, quiet-hour handling and failure modes, de-duplicated only by prompt instruction. A user-invisible architectural seam leaks into user-visible unreliability (F3).
4. **LLM-as-glue at trust-critical points:** timezone-change detection, month-day defaulting, complete-vs-skip choice, inbox-vs-timed choice, ghost-write disclosure. Snapshot-ID binding shows the better pattern (deterministic enforcement); the items above should follow it.
5. **Confirmation wording is not derived from facts:** success language, assumed values (defaulted day, DST-shifted time, inbox untimed) must be *carried by facts* and rendered verbatim, not re-derived by two successive LLMs (Main → Renderer) from the user's original words.
6. **Silent-degradation defaults** (invalid tz → Shanghai; DAO error → empty; unparseable future → pending zombie; ffmpeg-missing voice drop): each violates the project's own three-state observation discipline. Degrade *loudly*, toward safety, with a user-visible sentence.

## 5. Systemic risks (root causes affecting multiple features)

- **S1 · Fact-contract drift with dead validators (F1):** the envelope was the intended honesty layer; its mapper targets a previous service generation and its validator/shadow-checker are never invoked in production. Every feature that reports through facts inherits the risk.
- **S2 · Settlement-before-receipt (F2):** "inserted into outbox" is treated as "delivered" by background settlement, by turn outcome, and by eval simulation. One conflation, three surfaces.
- **S3 · Dual time semantics (F3, F7, F9, F10):** legacy recurrence dicts, RRULE strings, Chinese-format future strings, and LLM-invented dtstarts coexist; each edge (month-end, DST, missing day, quiet hours) is handled differently per path.
- **S4 · Prompt-only invariants:** quiet hours, month-day defaulting, complete-vs-skip, tz-change detection, renderer honesty — all enforced (or not) by instruction text rather than code. Prompt edits silently change product semantics.
- **S5 · No failure budget anywhere in background paths (F5, zombies):** retries without caps, windows that orphan work, heads-of-line queues. Failures accumulate invisibly until they become latency or cost incidents.
- **S6 · Single sequential background loop:** correct today, but reminder latency, proactive throughput and retry storms all share one thread of execution; it is the scaling ceiling (§6 Q6).
- **S7 · Test-assurance mirroring (§7):** tests feed the shapes the mapper expects, mock the boundary that fails in production, and assert idealized settlement — green suites systematically overstate user-level correctness.

## 6. What ten thousand users would surface first

In order: (1) **background saturation** — due-reminder generation is serial in one loop; at the top of an hour, thousands of reminders queue behind seconds-long generations and fire late, while any permanently-failing generation (F5) blocks the queue head for everyone; (2) **F1 confusion reports** ("明明改了它说没改") scaling with every edit/delete; (3) **lost reminders on channel errors (F2)** surfacing as distrust anecdotes rather than errors. The Mongo-polling user-message path with 10 workers (`AGENT_WORKERS=10` in `ecosystem.config.json`) is comparatively less exposed.

## 7. Testing-system audit (Phase 5)

Inventory at audit time: 100 test files under `tests/` (≈18.6k lines incl. eval runner), eval suites `cases.json` (23), `real_cases.json` (30), `flows_cases.json` (5); latest eval report (2027-01-01, `35accc6`, k=2, all suites) shows `complete=true, error_count=0` over 116 results. That is a serious eval program — multi-turn, undo, injection, group tags exist. The blind spots are structural, not effort-related:

1. **Fantasy shapes in fact tests (explains F1).** `test_fact_envelope.py` feeds delete results containing `deleted_reminders: [...]` — the legacy service shape the current `RRuleReminderService` never returns. The mapper passes its tests against a producer that no longer exists, and no test round-trips the real service output into the mapper. **Fix:** one parameterized round-trip per action using real service results (fake DAO), asserting `validate_facts(...) == []`.
2. **Dead validators.** `validate_facts`/`shadow_check_reminders` have zero production callers (grep). Tests exercise them as units; production never benefits. Wire them at the boundary (log-and-alert at minimum) or delete the illusion.
3. **Monthly-31 skip is asserted as correct** (`test_rrule_reminder.py::test_rrule_last_weekday_and_monthly_31_rfc_skip`). The test name is honest about RFC semantics; the product question (does the user want skipping?) is never asked. This is a wrong-expectation test per F7.
4. **Integration settlement expectations contradict production.** `tests/integration/test_monthly_poll.py` expects receipt-gated settlement (rejected send ⇒ reminder not completed, no advance; blocked generation ⇒ generated ≤ 1 and no retry an hour later) and legacy-recurrence rescheduling. Tracing production: completion fires on outbox insert (F2), legacy docs without `rrule/dtstart` are completed after first fire (`_handle_reminder_completion` else-branch), and blocked/empty generations retry next tick (F5). **Execution status unverified:** this session had no MongoDB on 127.0.0.1:27017 (connection refused, verified), so these integration tests could not be run here; they are not run by the documented unit command either. Whether they are currently red, skipped, or passing via harness patching is itself an audit question the team should answer explicitly — the semantics they encode are the *right* product semantics (F2/F5 fixes should make production match them).
5. **Future-time tests only use the legacy Chinese format** (`test_post_analyze_future_timezone.py`): the prompt's primary ISO format — the one that silently zombies (F3) — has no coverage, including quiet hours and past/unparseable times.
6. **Gate tests mock the gate.** `test_message_detection_gate` asserts delegation with a MagicMock gate and a single `"hello"` message; burst aggregation, sentence-form orders, and batch consumption (F4) are untested. (The dedicated `test_access_gate.py` referenced by grep does not exist at that path in this checkout.)
7. **DST-gap/ambiguous times: no coverage** (grep for DST-gap cases in unit tests: none). Month-end leap cases are covered for RFC skip, reinforcing F7.
8. **Eval honesty limits (acknowledged in evals README, still material):** subjective judging defaults to the same model (`COKE_EVAL_JUDGE_MODEL` unset) — correlated blind spots; outbox simulates acceptance so channel failure (F2) is out-of-scope by design; each case runs in an isolated temp DB/process, so cross-user/background-queue effects (§6) cannot appear. DB-state `turn_expect` assertions are a strength and should be extended (e.g., assert facts-envelope validity per turn, assert no zombie futures).
9. **Baseline run this session:** `test_fact_envelope + test_rrule_reminder + test_message_dispatcher_gate + test_post_analyze_future_timezone` → **50 passed, 1 failed** (`test_delivery_metadata_carries_facts`: `ServerSelectionTimeoutError`, no local MongoDB — infrastructure, unrelated to findings). Green-unit/fast confirmation that current tests do not detect F1/F3/F4/F6/F7/F9/F10/F11.

**Eval adjustments recommended:** (a) add service→facts round-trip validity as a per-turn assertion; (b) add channel-reject/timeout scenarios to eval delivery (receipt-gated settlement) once F2 lands; (c) add future-format and quiet-hour cases (ISO + Chinese, 01:00, past, garbage); (d) add burst-order, monthly-31-user-intent, DST-gap, snapshot-unavailable, and recurring-complete-vs-skip cases; (e) judge with a different model for subjective criteria or publish judge-disagreement rates; (f) record background-loop latency/queue age as a first-class metric before scale-up.

## 8. Release recommendations

**Must fix before expanding the user base**

1. F1 — align fact mapper with current service shapes; enforce `validate_facts` in production path; round-trip tests.
2. F2 — receipt-gated reminder settlement with bounded retry/dead-letter; surface channel failures.
3. F3 — single future-time parser (ISO + Chinese), no pending zombies on parse failure, coded quiet-hours + future-only validation.
4. F5 — attempt caps/backoff/dead-letter for reminder generation; prevent head-of-line starvation.

**Should fix before enabling the access gate / soon after**

5. F4 — batch-aware order detection; don't consume activation attempts on deny. Decide/document gate behavior for background reminders.
6. F6 — skip-next-occurrence action; disambiguate complete vs skip.
7. F8 — three-state snapshot (unavailable ≠ empty).
8. New-issue hygiene: promote `audit/reproduce_findings.py` checks into `tests/unit/` as proper assertions (they are written as CONFIRMED/FIXED reporters; invert to assert-correct-behavior when fixing).

**Decide explicitly (product calls, not bugs per se)**

9. F7 monthly-31 semantics (clamp vs skip) — one semantics everywhere, warned at creation.
10. F10 monthly-no-day default — one deterministic code-level default, stamped into facts.
11. F14 minimum reminder delay — justify or lower.
12. F9 timezone fallbacks and minute-offset support; travel-change detection beyond LLM discretion.

## 9. Reusable test assets delivered

- The deterministic reproduction script covers F1 for update and delete, plus F3, F4, F7, F8, F9, F10, F11 and F14. The F6 regression uses scratch MongoDB and simulated channel receipts. [Reproduction script](/data/projects/coke-agents/audit/reproduce_findings.py) · [F6 regression](/data/projects/coke-agents/audit/verify_product_journeys.py:261)
- This report: [`docs/audit/coke-independent-audit-2027-01-01.md`](/data/projects/coke-agents/docs/audit/coke-independent-audit-2027-01-01.md).

No other files were changed. No long-running or live-model eval was executed (deterministic findings did not require it; a live run would add cost and noise without changing any conclusion above).

## 10. Limitations and unverified items

- No local MongoDB at audit time (`127.0.0.1:27017` connection refused — verified), so integration tests (`test_monthly_poll`, `test_eval_delivery`) and any DAO-backed end-to-end path could not be executed. F2/F5/F12/F13 and the §7.4 contradiction are therefore **Code path** evidence, with the exact integration-test status explicitly unverified.
- User-visible wording outcomes that depend on Main/Renderer LLM choices (exact phrasing of F1 denials, F11 confirmations) are labeled accordingly; the underlying state/fact behavior is reproduced.
- Group-memory pollution and Ecloud-worker crash path are **hypotheses** requiring targeted tests (§3 secondary observations).
- Production was not inspected (per operating rules and audit scope); config-based statements (gate disabled, `AGENT_WORKERS=10`) come from this checkout's `config.json`/`ecosystem.config.json`.
