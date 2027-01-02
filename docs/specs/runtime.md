# Main Agent Runtime Design

> Status: Finalized — decision and rendering responsibilities separated (2026-12-31)
> Base commit: `fb5d27b` on `rebuild/reminder-stepwise`
> Language: Python 3.11+ (stay on Python; async-first runtime, no Rust rewrite)

This document defines the finalized target runtime architecture that evolves Coke's local `agent/runtime/` into a subagent-first, **standard Agent Loop** runtime with strict two-layer separation:
- **Main Agent**: pure rational orchestrator, zero persona, standard Agent Loop.
- **PersonaRenderer**: pure Coke voice, zero tools, streaming output.

---

## 0. Current-State Delta (as of `2dbf08c`)

Work already completed and verified on this branch:
- `68d94e3` + `2dbf08c` **removed `agno==3.3.6` from `requirements.txt` and eliminated every `from agno` / `import agno` import** across `agent/`, `connector/`, `dao/`, `entity/`, `util/`, `scripts/`, and `tests/`.
- `agent/runtime/` already exists with:
  - `agent/runtime/__init__.py`
  - `agent/runtime/tool.py` (`ToolSpec`, `@tool`, `TypeAdapter`-based JSON Schema generation, preserving `.entrypoint`)
  - `agent/runtime/agent.py` (`DeepSeekModel`, `RunMetrics`, `ToolCallRecord`, `RunOutput`, `RunChunk`, `Agent` with streaming, JSON schema injection, and tool loop)
- Verified via real-LLM 6-turn isolated E2E (`deepseek-v4-flash`, zero `agno`, 15/15 checks passed, 17 `usage_records`, 0 runner errors).
- **Deliberate naming deferral**: `agent/agno_agent/` keeps its directory name for now to avoid noisy multi-hundred-file diffs during stepwise refactors; it will be renamed only after legacy orchestrator/workflow files are retired.

Design references from `docs/competitive-analysis/`:
- **Instinct** (`instinct-architecture.md` §3.1–§3.4): Main Agent owns IM conversations and write authority; subagents report structured results back; minimal primitives with `hold` and Help gate.
- **OpenClaw** (`openclaw-architecture.md` §3–§4): Framework-free owned core; per-session serialization with queue coalescing (`collect` / `steer`); no blind replay of side effects; explicit delivery receipt; repeat-call guards.
- **Grok Bot** (`grok-bot-architecture.md` §3–§6): Source-based authority; memory is not a source of truth; forward-only triggers.
- **Muse** (`muse-architecture.md` §5.1–§5.4): Progressive discovery and keeping tasks open until user delivery.

---

## 1. Guiding Principle & Scope

**Core boundary:** Let Agents own semantic judgment (intent, whether the user changed their mind, confirmation, phrasing). Let Runtime enforce execution facts (who authorized what, whether a mutation committed, whether it ran twice, whether a message was actually accepted/delivered).

### Goals
- **Extend the existing `agent/runtime/`** — do **not** create a second parallel `LoopEngine`.
- **O(1) Main Agent primitive count** (`catalog`, `task`, `run_action`, `reply`, `hold`). Note: L1 domain index cost still grows linearly with number of domains until scaled into hierarchical/retrieval discovery at hundreds of domains.
- **Single-authority egress**: Only Main Agent may emit user-facing messages.
- **Subagent-first, single-engine runtime**: One engine drives Main Agent and all subagents via `AgentProfile`.
- **Default-merge concurrency with strict ownership separation**: Coalesce bursty user messages (`collect` + `steer`) while separating Session Lease, Task Lease, and Resource Version.
- **Future per-user optional VM extension point**: Allow sandboxed subagents to run in per-user VMs later without running normal chat turns inside a VM.

### Locked Architectural Decisions
- **Decision and rendering separation**: Main Agent carries **zero persona** and never speaks directly to the user; `PersonaRenderer` carries **zero tools** and streams Coke's voice from `ReplyDirective` on a fast/cheap model tier.
- **Standard Agent Loop**: Drop legacy `agno`-era shims (`stop_after_tool_call`, `tool_call_limit=1`, mixed JSON-mode shims) on the new runtime path.

### Explicitly Deferred / Rejected (Avoiding Over-Engineering)
- Renaming `agent/agno_agent/` right now.
- Building a second LLM judge or prose/regex guard validator on top of `PersonaRenderer`.
- Full generic `TaskManager` with `task.send` and nested multi-level task trees in v1 (v1 is single-level: `spawn`, `cancel`, `status`, `report`, `persist`, `recover`).
- Replacing all mutable payload dicts with custom deep-immutable wrapper libraries (copy at boundaries; use `tuple`/`frozenset` for security/authority fields).
- Treating 1,892-case full historical replay as an early-phase blocker (used at pre-cutover/rollout stage).
- Rewriting in Rust/Go/TypeScript or provisioning per-user VMs now.

---

## 2. High-Level Architecture

```mermaid
flowchart TD
    In["Channels / Scheduler / Task Reports"] --> Gate0["AccessGate (denied users never enter inbox)"]
    Gate0 --> Inbox["Persistent SessionInbox (Mongo events + seq + collect debounce)"]
    Inbox --> Lock["Session Lease (conversation_id serial + heartbeat + persistent fencing)"]
    Lock --> Main["Main Agent (existing LoopEngine, O(1) primitives)"]

    Main -- "catalog(query / action_id)" --> Reg["CapabilityRegistry (L1 index / L2 contracts / entitlements)"]
    Main -- "task(spawn/cancel/status)" --> TM["TaskManager (Task Lease + persistent ops + idempotency)"]
    Main -- "hold(reason)" --> Sleep["Turn Suspended (releases Session Lease)"]

    TM -- "local (default)" --> SubA["Domain Subagent (e.g. reminder, research)"]
    TM -- "sandbox_vm (future add-on)" --> SubVM["Sandboxed Subagent (per-user VM + bash)"]
    SubA -- "TaskReport (persisted event)" --> Inbox
    SubVM -- "TaskReport (persisted event)" --> Inbox

    Main -- "ReplyDirective (sole egress)" --> EGate["Egress Gate (seq / fencing / stale check)"]
    EGate --> PR["PersonaRenderer (zero tools, fast tier, streaming)"]
    PR -- "Segments (reply_id, segment_id)" --> Outbox["Outbox / outputmessages (honest receipt states)"]

    Main -. "turn outcome (skip rules preserved)" .-> PA["PostAnalyze Worker (field-level $set)"]
```

### Authority & Safety Rules
1. **Only Main Agent** decides what to do, when to stay quiet, and what facts to communicate.
2. **Subagents** never write to `outputmessages` or the renderer, never manage sibling tasks, and never receive raw credentials.
3. **Delegation shrinks authority**: `EventEnvelope.source` derives `trust_level` inside Runtime (callers cannot construct `source="external_data"` with `trust_level="instruction"`). Subtasks inherit the parent event's authority ceiling and can only narrow it.
4. **Due reminders cannot be silently swallowed**: Distinguish optional proactive check-ins (Main Agent may call `hold()` silently) from **user-requested due reminders** (Scheduler owns per-trigger delivery responsibility; never mark a reminder completed before the delivery/settlement outcome is recorded — fixing the current bug in `agent/runner/agent_background_handler.py:956` and `:1081`).
5. **Group chat isolation**: Every event binds a trusted `actor_user_id`. Conversations may be shared, but authorization is strictly per-actor (user B's "confirm" cannot authorize user A's delete). Fix `read_all_inputmessages` in `entity/message.py:78` to scope by `conversation_id` / `chatroom_name`.
6. **Deterministic control-plane notices** (`AccessGate` deny/expire, total LLM outage fallback) bypass the LLM and write directly to the outbox before inbox ingestion.

---

## 3. Core Contracts (`agent/runtime/contracts.py`)

### 3.1 `ScopeContext` vs `TurnState` vs `ExternalScope`
Separate immutable isolation identity from mutable per-turn working state and VM-safe subsets:

```python
@dataclass(frozen=True)
class ScopeContext:
    user_id: str
    actor_user_id: str
    character_id: str
    conversation_id: str
    platform: str
    turn_id: str
    logical_turn_key: str
    source_message_ids: tuple[str, ...]
    message_ts: int
    reference_now_ts: int
    user_timezone: str
    locale: str
    message_source: Literal["user", "task_report", "wake_trigger", "system"]
    trust_level: Literal["instruction", "data"]
    allowed_action_classes: frozenset[str]
    monotonic_deadline: float
    task_id: Optional[str] = None
    parent_task_id: Optional[str] = None
    entitlements: frozenset[str] = frozenset()
```

- **`ExternalScope`** (for future `sandbox_vm`): Exposes only `user_id` (opaque tenant key), `task_id`, `user_timezone`, `locale`, and `monotonic_deadline` — **never** session tokens, fencing versions, or internal DB keys.
- **`TurnState`** (runtime-owned mutable object passed explicitly to handlers, replacing `contextvars` in `reminder_tools.py` and `timezone_tools.py`): Holds `consumed_event_seq`, `reminder_snapshot`, `tool_facts` (reusing `agent/agno_agent/services/fact_envelope.py`), `operation_records`, `style_directives`, and `turn_degraded`.
- `logical_turn_key` reuses the exact derivation in `agent/agno_agent/services/turn_identity.py`.

### 3.2 `EventEnvelope` (Runtime-Constructed Provenance)
```python
@dataclass(frozen=True)
class EventEnvelope:
    event_id: str
    conversation_id: str
    seq: int
    source: Literal["user_message", "task_report", "wake_trigger", "external_data"]
    actor_user_id: str
    character_id: str
    platform: str
    source_message_id: Optional[str]
    payload: Mapping[str, Any]
    created_at: float
    trust_level: Literal["instruction", "data"]
```

- Constructed only via `EventEnvelope.from_source(...)`, which computes `trust_level` deterministically (`"instruction"` only for `user_message`; `"data"` for everything else).
- `payload` is deep-copied on construction and on cross-task handoff.
- Structural framing: tool results, task reports, memory recalls, and web fetches enter model history as data/tool roles — never impersonating `user` instructions.

### 3.3 `AgentProfile` & `ExecutionTarget`
```python
ExecutionTarget = Literal["local", "sandbox_vm"]

@dataclass(frozen=True)
class BudgetSpec:
    max_steps: int = 12
    tool_timeout_s: float = 30.0
    turn_timeout_s: float = 120.0
    max_output_tokens: int = 8000
    repeat_call_limit: int = 2
    max_concurrent_tasks: int = 4
    max_tasks_per_turn: int = 6
    max_turn_tokens: int = 60000
```

- Keep `max_output_tokens = 8000` (per the truncation lesson in `agent/agno_agent/agents/__init__.py`).
- Budgets apply to the **whole task tree** (per-turn total tokens, task count, concurrent tasks, and inherited `monotonic_deadline`).
- `repeat_call_limit` counts only real executions (not Help gate blocks) and resets after any mutating call changes state.

### 3.4 `CapabilitySpec` (Derived Schemas + Operational Metadata)
```python
@dataclass(frozen=True)
class CapabilitySpec:
    action_id: str
    domain: str
    summary: str
    contract_doc: str
    mutating: bool
    idempotent: bool
    retryable: bool
    resource_class: str
    timeout_s: float
    allowed_sources: frozenset[str]
    version: str = "v1"
    execution_target: ExecutionTarget = "local"
    required_entitlement: Optional[str] = None
```

- `args_schema` is derived from handler signatures via the existing `ToolSpec` / Pydantic `TypeAdapter` helper in `agent/runtime/tool.py` — no hand-maintained duplicate dicts.
- Help gate blocks the first un-read call to a non-trivial action and returns `{"status": "blocked_contract_required", "contract": spec.contract_doc}`.
- Default-deny policy matrix: `allowed_sources × mutating × action_class` checked at **both** Main dispatch (`task.spawn` / `run_action`) and Subagent tool execution.

### 3.5 Operations, Tasks & Subagent Context
- **Operation Ledger** (`operations` collection, stable idempotency):
  - Keyed by a runtime-issued **`operation_id`** tied to `(source_message_ids, logical_action, target_ids)` — **not** `(task_id, tool_call_id)`, which changes on retries or respawned subagents.
  - Written *before* a mutating tool executes with state `pending → committed | failed | outcome_unknown`.
  - Bulk/destructive mutations (like delete-all) must bind the exact presented `target_ids` and object versions; if the live set changed before commit, reject and hand back to Main Agent (replacing the current `delete_all_by_user` `delete_many` behavior in `dao/reminder_dao.py:499` and preserving archive/undo).
- **Minimal v1 TaskManager** (`tasks` collection, persistent):
  - Operations: `spawn`, `cancel`, `status`, `report`, `persist`, `recover` (defer `task.send` and nested task trees).
  - Track three separate dimensions:
    1. `exec_state`: `queued | running | cancel_requested | cancelled | timed_out | completed | failed`
    2. `op_outcome`: `none | succeeded | partial | failed | outcome_unknown`
    3. `delivery_state`: `pending | queued_outbox | accepted | delivered | failed | expired | closed`
  - `needs_input` terminates the current subagent instance cleanly with `needs_user_input`; follow-up spawns a new instance.
  - **Sync-vs-async lock rule**: A sync-waited subagent **must never** attempt to acquire the parent Session Lease.
  - **Subagent read access**: Beyond `context_tail`, subagents get a scoped read-only paginated history lookup tool so cross-month references ("that reminder from last month") do not depend solely on Main Agent summarization.

### 3.6 `ReplyDirective` & Streaming `PersonaRenderer`
Reconcile directly with `agent/agno_agent/services/fact_envelope.py` instead of inventing a parallel fact structure:
- Reuse `fact_envelope` items (`verified_facts`) plus rendered display order snapshots (preserving verbatim IDs, order, and versions so "delete the second one" resolves to what the user actually saw).
- **Mandatory two-layer separation**:
  - **Main Agent** emits a concise `ReplyDirective` (`intent`, `verified_facts`, `must_not_claim`, `suggested_media`, `tone_hint`) — zero persona text, zero internal IDs/errors/tool names.
  - **`PersonaRenderer`** holds **zero tools**, runs on a fast/cheap model tier (non-thinking), and exposes an `AsyncIterator[RenderedSegment]` yielding incremental `(reply_id, segment_id, message_type, content, emotion, metadata)` segments compatible with existing media conversion (`image` / `voice` / `text`, URLs, `voice_length`, typing offsets, rollback on error).
- **POC evidence (2026-12-31, 8 scenarios, real `deepseek-v4-flash`)**: The two-layer runtime passed **16/16** checks with zero fact distortion, accurately queried live DB on S4/S6, and added only **~+330–600 tokens / +0.4–1.0s** per apples-to-apples turn (e.g., S1 chat: 972 tok / 1.4s vs 641 tok / 1.0s; S5 delete: 17,834 tok / 4.1s vs 24,142 tok / 4.1s).
- **Hard grounding rule for Main Agent**: Queries, updates, or deletes of live personal state (reminders, timezone, etc.) must always invoke the owning domain subagent — never answer from conversation memory alone.

---

## 4. Main Agent Primitives & Request Modes

| Primitive | Purpose |
| --- | --- |
| `catalog(query?, action_id?)` | L1 capability/profile search and L2 contract loader (satisfies Help gate). |
| `task(op, profile?, goal?, target_ids?, task_id?, wait_mode?)` | Minimal v1 lifecycle (`spawn`, `cancel`, `status`). `wait_mode="sync" \| "async"`. |
| `run_action(action_id, args)` | Typed dispatch for non-subagent runtime/read actions (e.g., `memory.search`, `history.page`). Business mutations (reminders, timezone) go exclusively through their owning subagent — no duplicate `wake.schedule` bypassing Reminder Subagent. |
| `reply(directive_or_text)` | Sole egress into the Egress Gate / Renderer. |
| `hold(reason)` | Releases Session Lease and suspends turn until next persisted event (only silent for optional check-ins, never swallows due reminders). |

### DeepSeek Request-Mode Rule (Extending `agent/runtime/agent.py`)
- DeepSeek does not compose `response_format={"type": "json_object"}` cleanly with native `tools`.
- Extend the existing `agent/runtime/agent.py` (do not build a second loop):
  - Tool-calling rounds omit `response_format={"type": "json_object"}` and pass native `tools`.
  - Schema-only JSON rounds omit `tools` and use `response_format={"type": "json_object"}` with automatic schema injection (already fixed in `2dbf08c`).
  - Deduplicate the shared async/sync loop logic in `agent/runtime/agent.py`.
- Model-facing JSON tool schemas and error payload shapes for the 5 primitives will be finalized alongside `agent/runtime/primitives.py` in Phase 1 (including tests against real DeepSeek tool-calling).

---

## 5. Concurrency, Persistence & Honest Delivery

### 5.1 Three Separate Ownership Locks
| Ownership | Protects | Storage |
| --- | --- | --- |
| **Session Lease** | Main Agent conversation state and egress commit | `locks` collection + TTL index on `expires_at` (verify via `index_information()`) + background heartbeat renew |
| **Persistent Fencing Version** | Prevents stale commits even after TTL deletes a lock doc | Monotonic counter stored on the `conversations` doc (never inside the TTL-deleted lock doc) |
| **Task Lease** | Async subagent execution, recovery, and reporting | `tasks` collection (independent of parent Session Lease lifetime) |

- Conditional writes check the persisted fencing version at commit time (check-then-write is not sufficient).
- Provide an explicit backward-compatible adapter so legacy lock callers keep working during stepwise migration.

### 5.2 Persistent `SessionInbox` & Steer Commit Gate
- Backed by a Mongo collection (`inbox_events`) with per-conversation monotonic `seq`, `status` (`pending → claimed → acked | expired`), claim timestamp, and TTL cleanup for old acked events. Redis (when `COKE_QUEUE_MODE="redis"`) serves only as a wakeup nudge; Mongo stays the source of truth.
- **Entry debounce (`collect`)**: Coalesce rapid `user_message` events within a configurable window (default `500ms`–`1200ms`).
- **Atomic commit check on `steer`**: Check `latest_seq == consumed_event_seq` **immediately before** each of:
  - `task(op="spawn")`
  - `run_action` (mutating)
  - `reply` (and before each persisted media segment)
  - `hold` (prevents lost wakeups if a `TaskReport` arrives right before sleeping)
  If newer events exist, abort the commit and return them to Main Agent to re-decide.
- **In-flight queued output handling**: Distinguish `sent` (correct via follow-up message), `pending` un-claimed (may be cancelled/superseded), `sending` (wait for actual channel response), and `partially_sent` (handle only remaining unsent segments).

### 5.3 Sync Thread Timeouts (`asyncio.to_thread` Caveat)
- `asyncio.wait_for(asyncio.to_thread(...))` **cannot stop a thread that already started writing to Mongo**.
- Any timeout or cancellation on a mutating synchronous call transitions the operation to `outcome_unknown` (never immediately `"failed"` and never auto-retried). Recovery reconciles against the `operations` ledger and live DB state.

### 5.4 Honest Channel Receipt Semantics
Current `connector/ecloud/ecloud_output.py:124-129` writes `status="handled"` regardless of whether Ecloud returned `code="1000"` or `"1001"`. Replace with explicit states:
- `queued`: written to `outputmessages`
- `sending`: claimed by output worker
- `accepted`: channel API explicitly confirmed acceptance (e.g., Ecloud `code == "1000"`)
- `delivered`: actual end-user delivery evidence (only when the channel provides it)
- `failed`: explicit rejection/error
- `unknown`: timeout/network ambiguity after send started

Do not claim user delivery when only `accepted` is proven. Add receipt expiry/escalation so tasks never hang forever if an output worker is down.

### 5.5 Entry Boundary & `handle_message` Compatibility
- Current `MessageAcquirer` (`agent/runner/message_processor.py:201`) acquires the session lock *before* calling `handle_message`, and `agent_background_handler.py:430` expects `(resp_messages, context, _, is_content_blocked)`.
- New runtime owns input claim, Session Lease acquisition, and release at a single top-level runner entry behind a feature flag (`COKE_RUNTIME_MODE=legacy|main_v1`), with a thin compatibility adapter returning `(resp_messages, context, _, is_content_blocked)` while legacy callers coexist.

### 5.6 `PostAnalyze` & Scheduler Ownership
- Field ownership matrix (no competing writers):
  - `conversations.conversation_info.chat_history`: Main turn / outbox commit only.
  - `conversations.conversation_info.future`: Scheduler / `PostAnalyze` only (single owner; `wake.schedule` is reserved for internal runtime/task wakeups, never creating user-facing reminders or duplicating `future`).
  - `relations.{user_info, character_info, relationship, style_directives}`: `PostAnalyze` only, using field-level `$set` with atomic version increment (no whole-doc `replace_one`).
  - `reminders`: Reminder Subagent + Scheduler only.
- Preserve existing skip rules (e.g., reminder-delivery turns skip `PostAnalyze` LLM).

---

## 6. Failure-Mode Table

| Failure | Behavior | Fail Mode |
| --- | --- | --- |
| LLM outage / timeout | Return no fabricated commitment; emit safe minimal notice if user turn; do not mark due reminder done | Fail closed |
| Mongo unavailable | Refuse mutating actions and lock claims; log `unavailable` distinctly from `empty` | Fail closed |
| Session Lease lost mid-turn | Abort pending `reply` / unsent segments; existing `outcome_unknown` ops reconciled on next turn | Fail closed |
| Sync mutating call times out | Record `outcome_unknown` in `operations`; no blind retry; reconcile live DB state | Fail closed |
| Renderer yields invalid/empty output | Roll back unsent segments; do not send raw internal errors/IDs | Fail closed |
| Output worker down / receipt timeout | Leave receipt `queued`/`unknown`; expire task wait with escalation status | Explicit unknown |
| Process crash after DB mutation | On startup, reconcile `pending`/`outcome_unknown` operations and orphaned `running` tasks against DB state | Reconcile |
| PostAnalyze failure | Log and skip; never affect delivered turn | Fail open |

---

## 7. Future Extension Point: Optional Per-User VM

- Normal turns (`Main Agent`, `reminder`, `research`, API domains) run with `execution_target="local"`.
- Optional VM subagents declare `execution_target="sandbox_vm"` and `required_entitlement="user_vm"`.
- `SandboxProvider` receives **`ExternalScope`** (never `ScopeContext` / `lock_token` / `fencing_version`):
  ```python
  class SandboxProvider(Protocol):
      async def execute(
          self,
          scope: ExternalScope,
          brief: TaskBrief,
          abort: asyncio.Event,
      ) -> TaskReport: ...
  ```
- Real `bash`, filesystem access, and fill-only credentials live strictly inside the user's VM subagent.

---

## 8. Incremental Migration Plan (Flag-Gated Slices)

Replaces the old big-bang Phase 3. Every slice lands as small commits on `rebuild/reminder-stepwise` behind `COKE_RUNTIME_MODE`, keeping the legacy path runnable until the slice's gate passes and rollback is verified.

1. **Slice 0 — Design & Baseline Alignment** (this revision)
   - Align with `docs/specs/reminder-agent.md` and `docs/guard-cases.md`.
   - Record reminder behavior baseline (unit tests + isolated Mongo tests covering ambiguous target, delete-by-id, monthly, overdue, delete-all snapshot binding).
   - Keep `agent/agno_agent/` name until Slice 6.
2. **Slice 1 — Refactor Existing `agent/runtime/`**
   - Deduplicate async/sync loops in `agent/runtime/agent.py`; enforce request-mode separation (tools vs `json_object`).
   - Add `contracts.py`, `registry.py` (L1/L2 + Help gate), and model-facing primitive schemas with unit tests (no Mongo required).
3. **Slice 2 — Persistence & Honest Safety Foundations**
   - Add Mongo-backed `inbox_events`, `operations`, `tasks`, persistent fencing version on `conversations`, and TTL index on `locks` (verify via `index_information()`).
   - Three verified existing bugs **fixed in `4115bd5`**:
     1. `connector/ecloud/ecloud_output.py` honest receipt states (`code == "1000"` vs failed).
     2. `entity/message.py` `read_all_inputmessages` scoped by `chatroom_name`.
     3. `agent/runner/agent_background_handler.py` due-reminder completion settled *after* non-empty delivery check.
4. **Slice 3 — Reminder Subagent Slice (Isolated)**
   - Wrap reminder + timezone behind `reminder` profile (ordered dependency: timezone update precedes reminder time computation when both appear in one turn).
   - Replace `delete_all_by_user` blind `delete_many` with snapshot-bound target IDs + version check + archive.
   - Migrate `reminder_tools.py` / `timezone_tools.py` off `contextvars` onto explicit `TurnState`.
   - Note old-vs-new reminder schema (`user_id/status/next_trigger_time` vs `owner_user_id/lifecycle_state/next_fire_at`) explicitly in the DAO adapter.
5. **Slice 4 — Main Agent + `PersonaRenderer` Integration Test**
   - Run real-LLM integration tests covering Coke's full persona prompt in `PersonaRenderer`, reminder baseline + compound intents + burst `collect`/`steer` + prompt-injection cases with **DB state assertions**.
   - Measure latency (including debounce + streaming first chunk + media), token cost & LLM call count vs current baseline, and persona fidelity.
6. **Slice 5 — Cutover Behind Flag + Rollback Verification**
   - Route runner entry via `COKE_RUNTIME_MODE=main_v1`, test rollback back to `legacy`, verify `PostAnalyze` field-level `$set` + skip rules, and run isolated Mongo integration + channel acceptance.
7. **Slice 6 — Legacy Cleanup & Expansion**
   - Only after Slice 5 passes: remove `OrchestratorAgent`, `PrepareWorkflow`, `StreamingChatWorkflow`, legacy `CONTEXTPROMPT_提醒未执行` patches, and optionally rename `agent/agno_agent/`.
   - Add new domain profiles and future `SandboxProvider` on top of the stabilized runtime.

---

## 9. Remaining Open Questions for Slice 4 Tuning

1. **`collect` debounce window**: `500ms` vs `1200ms` on WeChat (responsiveness vs burst coalescing).
2. **Help gate scope**: Per-turn vs per-session cache (measure blocked-call latency and token overhead).
3. **Primitive shape**: Strongly-typed top-level `task` vs routing `task.*` through `run_action` on `deepseek-v4-flash`.
4. **Old `reminder_detect` constraint**: Confirm removing `tool_call_limit=1` inside the `reminder` subagent improves multi-clause accuracy without increasing duplicate writes once `operations` idempotency is active.
5. **`PersonaRenderer` model tier**: Benchmark smallest/fastest model that preserves Coke's voice and multi-segment formatting cleanly.
