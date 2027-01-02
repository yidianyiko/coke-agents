import asyncio
import time

from agent.runtime.contracts import (
    ALL_ACTION_CLASSES,
    BudgetSpec,
    ScopeContext,
    TaskBrief,
    TaskReport,
    TurnState,
)
from agent.runtime.inbox import SessionInbox
from agent.runtime.locks import SessionLeaseManager
from agent.runtime.store import InMemoryRuntimeStore
from agent.runtime.task_manager import TaskManager, derive_operation_id


def _make_scope(
    *,
    conversation_id: str = "conv_1",
    logical_turn_key: str = "turn_abc",
    source_message_ids: tuple[str, ...] = ("m1", "m2"),
    parent_task_id: str | None = None,
    deadline_offset_s: float = 30.0,
) -> ScopeContext:
    return ScopeContext(
        user_id="u1",
        actor_user_id="u1",
        character_id="c1",
        conversation_id=conversation_id,
        platform="wechat",
        turn_id="t_1",
        logical_turn_key=logical_turn_key,
        source_message_ids=source_message_ids,
        message_ts=1700000000,
        reference_now_ts=1700000000,
        user_timezone="Asia/Shanghai",
        locale="zh-CN",
        message_source="user",
        trust_level="instruction",
        allowed_action_classes=ALL_ACTION_CLASSES,
        monotonic_deadline=time.monotonic() + deadline_offset_s,
        parent_task_id=parent_task_id,
    )


def _make_brief(
    *,
    task_id: str = "",
    profile: str = "reminder",
    goal: str = "create reminder",
    wait_mode: str = "sync",
    operation_id: str = "",
    target_ids: tuple[str, ...] = (),
) -> TaskBrief:
    return TaskBrief(
        task_id=task_id,
        profile=profile,
        goal=goal,
        inputs={"title": "drink water"},
        context_tail=(),
        wait_mode=wait_mode,
        operation_id=operation_id,
        target_ids=target_ids,
    )


def test_derive_operation_id_stable_across_order_and_retries():
    op1 = derive_operation_id("turn_1", ["m2", "m1"], "reminder.delete", ["r2", "r1"])
    op2 = derive_operation_id("turn_1", ["m1", "m2"], "reminder.delete", ["r1", "r2"])
    op3 = derive_operation_id("turn_1", ["m1", "m2"], "reminder.delete", ["r1", "r3"])

    assert len(op1) == 24
    assert op1 == op2
    assert op1 != op3


async def test_sync_spawn_mutating_records_pending_then_committed():
    store = InMemoryRuntimeStore()
    tm = TaskManager(store)
    scope = _make_scope()
    brief = _make_brief(target_ids=("rem_1",))
    seen_op_states = []

    async def runner(ctx: ScopeContext, b: TaskBrief, abort: asyncio.Event):
        op = store.get_operation(b.operation_id)
        seen_op_states.append(op["state"])
        return TaskReport(
            task_id=b.task_id,
            profile=b.profile,
            exec_state="completed",
            op_outcome="succeeded",
            mutated=True,
            facts=[{"kind": "created", "id": "rem_1"}],
            operation_id=b.operation_id,
        )

    report = await tm.spawn(scope, brief, runner, wait_mode="sync", mutating=True)
    assert seen_op_states == ["pending"]
    assert report.exec_state == "completed"
    assert report.op_outcome == "succeeded"

    op = store.get_operation(report.operation_id)
    assert op["state"] == "committed"

    calls = 0

    async def second_runner(ctx: ScopeContext, b: TaskBrief, abort: asyncio.Event):
        nonlocal calls
        calls += 1
        return TaskReport(
            task_id=b.task_id,
            profile=b.profile,
            exec_state="completed",
            op_outcome="succeeded",
        )

    retry_report = await tm.spawn(
        scope,
        brief,
        second_runner,
        wait_mode="sync",
        mutating=True,
    )
    assert calls == 0
    assert retry_report.op_outcome == "succeeded"
    assert retry_report.errors[0]["code"] == "duplicate_operation_committed"


async def test_sync_spawn_accepts_four_arg_turn_state_runner():
    store = InMemoryRuntimeStore()
    tm = TaskManager(store)
    scope = _make_scope()
    brief = _make_brief()
    turn_state = TurnState(consumed_event_seq=5)

    async def runner_with_state(
        ctx: ScopeContext,
        state: TurnState,
        b: TaskBrief,
        abort: asyncio.Event,
    ):
        state.mutated = True
        return TaskReport(
            task_id=b.task_id,
            profile=b.profile,
            exec_state="completed",
            op_outcome="succeeded",
            mutated=True,
        )

    report = await tm.spawn(
        scope,
        brief,
        runner_with_state,
        wait_mode="sync",
        turn_state=turn_state,
    )
    assert report.exec_state == "completed"
    assert turn_state.mutated is True


async def test_mutating_sync_thread_timeout_marks_outcome_unknown_and_blocks_retry():
    store = InMemoryRuntimeStore()
    tm = TaskManager(store)
    scope = _make_scope()
    brief = _make_brief(target_ids=("rem_9",))
    started = 0

    def slow_sync_mutation(ctx: ScopeContext, b: TaskBrief, abort: asyncio.Event):
        nonlocal started
        started += 1
        time.sleep(0.25)
        return TaskReport(
            task_id=b.task_id,
            profile=b.profile,
            exec_state="completed",
            op_outcome="succeeded",
            mutated=True,
        )

    report = await tm.spawn(
        scope,
        brief,
        slow_sync_mutation,
        wait_mode="sync",
        budget=BudgetSpec(tool_timeout_s=0.05),
        mutating=True,
    )
    assert report.exec_state == "timed_out"
    assert report.op_outcome == "outcome_unknown"
    assert report.op_outcome != "failed"

    op = store.get_operation(report.operation_id)
    assert op["state"] == "outcome_unknown"

    retry_report = await tm.spawn(
        scope,
        brief,
        slow_sync_mutation,
        wait_mode="sync",
        budget=BudgetSpec(tool_timeout_s=0.5),
        mutating=True,
    )
    assert started == 1
    assert retry_report.op_outcome == "outcome_unknown"
    assert retry_report.errors[0]["code"] == "operation_requires_reconciliation"

    await asyncio.sleep(0.25)


async def test_async_spawn_enqueues_task_report_after_parent_lease_released():
    store = InMemoryRuntimeStore()
    inbox = SessionInbox(store)
    leases = SessionLeaseManager(store)
    tm = TaskManager(store, inbox=inbox)

    parent_lease = leases.acquire("conv_1", owner_id="parent", timeout_s=30)
    assert parent_lease is not None
    scope = _make_scope()
    brief = _make_brief(profile="research", wait_mode="async")

    gate = asyncio.Event()

    async def research_runner(ctx: ScopeContext, b: TaskBrief, abort: asyncio.Event):
        await gate.wait()
        return TaskReport(
            task_id=b.task_id,
            profile=b.profile,
            exec_state="completed",
            op_outcome="none",
            facts=[{"summary": "found answer"}],
        )

    initial = await tm.spawn(scope, brief, research_runner, wait_mode="async")
    assert initial.exec_state == "running"
    assert tm.status(initial.task_id).exec_state == "running"

    assert leases.release(parent_lease) is True
    assert leases.verify(parent_lease) is False

    gate.set()
    await tm.await_background_tasks()

    final = tm.status(initial.task_id)
    assert final.exec_state == "completed"
    assert final.facts == [{"summary": "found answer"}]

    events = inbox.claim_pending("conv_1")
    assert len(events) == 1
    assert events[0].source == "task_report"
    assert events[0].trust_level == "data"
    assert events[0].payload["task_id"] == initial.task_id
    assert events[0].payload["report"]["exec_state"] == "completed"


async def test_cancel_sets_abort_event_and_marks_cancel_requested():
    store = InMemoryRuntimeStore()
    tm = TaskManager(store)
    scope = _make_scope()
    brief = _make_brief(profile="research", wait_mode="async")
    saw_abort = asyncio.Event()

    async def cancellable_runner(ctx: ScopeContext, b: TaskBrief, abort: asyncio.Event):
        await abort.wait()
        saw_abort.set()
        return TaskReport(
            task_id=b.task_id,
            profile=b.profile,
            exec_state="completed",
        )

    started = await tm.spawn(scope, brief, cancellable_runner, wait_mode="async")
    cancel_report = tm.cancel(started.task_id)
    assert cancel_report is not None
    assert cancel_report.exec_state == "cancel_requested"

    await asyncio.wait_for(saw_abort.wait(), timeout=1.0)
    await tm.await_background_tasks()

    final = tm.status(started.task_id)
    assert final.exec_state == "cancelled"
    assert tm.cancel("does_not_exist") is None


async def test_concurrency_and_total_task_limits_and_no_nesting():
    store = InMemoryRuntimeStore()
    tm = TaskManager(store)
    scope = _make_scope()
    gate = asyncio.Event()

    async def hold_runner(ctx: ScopeContext, b: TaskBrief, abort: asyncio.Event):
        await gate.wait()
        return TaskReport(task_id=b.task_id, profile=b.profile, exec_state="completed")

    budget = BudgetSpec(max_concurrent_tasks=1, max_tasks_per_turn=2)
    t1 = await tm.spawn(
        scope,
        _make_brief(profile="p1", wait_mode="async"),
        hold_runner,
        wait_mode="async",
        budget=budget,
    )
    assert t1.exec_state == "running"

    rejected_concurrent = await tm.spawn(
        scope,
        _make_brief(profile="p2", wait_mode="async"),
        hold_runner,
        wait_mode="async",
        budget=budget,
    )
    assert rejected_concurrent.exec_state == "failed"
    assert rejected_concurrent.errors[0]["code"] == "concurrency_limit_exceeded"

    gate.set()
    await tm.await_background_tasks()

    t2 = await tm.spawn(
        scope,
        _make_brief(profile="p2", wait_mode="sync"),
        hold_runner,
        wait_mode="sync",
        budget=budget,
    )
    assert t2.exec_state == "completed"

    rejected_total = await tm.spawn(
        scope,
        _make_brief(profile="p3", wait_mode="sync"),
        hold_runner,
        wait_mode="sync",
        budget=budget,
    )
    assert rejected_total.exec_state == "failed"
    assert rejected_total.errors[0]["code"] == "max_tasks_per_turn_exceeded"

    nested_scope = _make_scope(parent_task_id=t1.task_id)
    rejected_nested = await tm.spawn(
        nested_scope,
        _make_brief(profile="child", wait_mode="sync"),
        hold_runner,
        wait_mode="sync",
    )
    assert rejected_nested.exec_state == "failed"
    assert rejected_nested.errors[0]["code"] == "nested_task_disallowed"


def test_recover_orphaned_marks_stale_tasks_and_pending_ops_outcome_unknown():
    now_ts = 1000.0
    store = InMemoryRuntimeStore()
    tm = TaskManager(store, clock=lambda: now_ts)

    store.insert_operation_if_absent(
        {
            "operation_id": "op_stale",
            "conversation_id": "conv_1",
            "user_id": "u1",
            "logical_turn_key": "turn_1",
            "action_id": "reminder",
            "target_ids": ["r1"],
            "state": "pending",
            "created_at": 600.0,
            "updated_at": 600.0,
            "task_id": "task_stale",
        }
    )
    store.insert_task(
        {
            "task_id": "task_stale",
            "profile": "reminder",
            "conversation_id": "conv_1",
            "logical_turn_key": "turn_1",
            "operation_id": "op_stale",
            "mutating": True,
            "exec_state": "running",
            "op_outcome": "none",
            "delivery_state": "pending",
            "created_at": 600.0,
            "updated_at": 600.0,
        }
    )
    store.insert_task(
        {
            "task_id": "task_fresh",
            "profile": "research",
            "conversation_id": "conv_1",
            "logical_turn_key": "turn_1",
            "operation_id": "op_fresh",
            "mutating": False,
            "exec_state": "running",
            "op_outcome": "none",
            "delivery_state": "pending",
            "created_at": 950.0,
            "updated_at": 950.0,
        }
    )

    recovered = tm.recover_orphaned(max_age_s=300.0, now_ts=now_ts)
    assert [r.task_id for r in recovered] == ["task_stale"]
    assert recovered[0].exec_state == "timed_out"
    assert recovered[0].op_outcome == "outcome_unknown"

    assert store.get_operation("op_stale")["state"] == "outcome_unknown"
    assert tm.status("task_fresh").exec_state == "running"
