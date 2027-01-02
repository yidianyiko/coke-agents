import asyncio
import time
from typing import Any, Dict, List

import pytest

from agent.runtime.contracts import (
    DeliveryReceipt,
    EventEnvelope,
    RenderedSegment,
    ReplyDirective,
)
from agent.runtime.runner_adapter import run_turn_compat
from agent.runtime.service import MainDecision, AgentRuntimeService
from agent.runtime.store import InMemoryRuntimeStore
from agent.runtime.task_manager import TaskManager


class _StaticLoop:
    def __init__(self, decision: MainDecision) -> None:
        self._decision = decision

    async def run(self, events: List[EventEnvelope]) -> MainDecision:
        del events
        return self._decision


class _SingleSegmentRenderer:
    async def stream(self, directive: ReplyDirective, context: Dict[str, Any]):
        del context
        yield RenderedSegment(
            reply_id=directive.reply_id,
            segment_id="seg_1",
            message_type="text",
            content=directive.intent,
        )


def _user_event() -> EventEnvelope:
    return EventEnvelope.from_source(
        event_id="ev_u1",
        conversation_id="conv_1",
        seq=1,
        source="user_message",
        actor_user_id="u1",
        character_id="c1",
        platform="wechat",
        payload={"message": "hello"},
        created_at=time.time(),
        source_message_id="m1",
    )


@pytest.mark.asyncio
async def test_post_analyze_hook_skips_non_delivered_outcomes() -> None:
    calls: List[str] = []

    async def hook(scope: Any, state: Any, result: Any) -> None:
        del scope, state
        calls.append(result.outcome)

    empty_svc = AgentRuntimeService(
        loop_factory=lambda **kw: _StaticLoop(MainDecision(action="none")),
        renderer=_SingleSegmentRenderer(),
        post_analyze_hook=hook,
    )
    empty_res = await empty_svc.run_turn(
        events=[_user_event()],
        user={"_id": "u1"},
        character={"_id": "c1"},
        conversation={"_id": "conv_1", "platform": "wechat"},
    )
    assert empty_res.outcome == "empty"
    assert calls == []

    failed_svc = AgentRuntimeService(
        loop_factory=lambda **kw: _StaticLoop(
            MainDecision(
                action="reply",
                reply_directive=ReplyDirective(reply_id="r1", intent="hi"),
            )
        ),
        renderer=_SingleSegmentRenderer(),
        outbox_writer=lambda scope, seg, fv: DeliveryReceipt(state="failed", error="api_err"),
        post_analyze_hook=hook,
    )
    failed_res = await failed_svc.run_turn(
        events=[_user_event()],
        user={"_id": "u1"},
        character={"_id": "c1"},
        conversation={"_id": "conv_1", "platform": "wechat"},
    )
    assert failed_res.outcome == "failed"
    assert calls == []

    ok_svc = AgentRuntimeService(
        loop_factory=lambda **kw: _StaticLoop(
            MainDecision(
                action="reply",
                reply_directive=ReplyDirective(reply_id="r2", intent="hi"),
            )
        ),
        renderer=_SingleSegmentRenderer(),
        outbox_writer=lambda scope, seg, fv: DeliveryReceipt(state="accepted"),
        post_analyze_hook=hook,
    )
    ok_res = await ok_svc.run_turn(
        events=[_user_event()],
        user={"_id": "u1"},
        character={"_id": "c1"},
        conversation={"_id": "conv_1", "platform": "wechat"},
    )
    assert ok_res.outcome == "delivered"
    assert calls == ["delivered"]


@pytest.mark.asyncio
async def test_due_reminder_uses_main_loop_refuses_hold_and_skips_post_analyze() -> None:
    calls: List[str] = []
    loop_calls: List[str] = []

    async def hook(scope: Any, state: Any, result: Any) -> None:
        del scope, state
        calls.append(result.outcome)

    def _hold_loop(**kw: Any) -> Any:
        del kw
        loop_calls.append("hold")
        return _StaticLoop(MainDecision(action="hold", hold_reason="quiet"))

    hold_svc = AgentRuntimeService(
        loop_factory=_hold_loop,
        renderer=_SingleSegmentRenderer(),
        post_analyze_hook=hook,
    )
    msgs, ctx, _, _ = await run_turn_compat(
        hold_svc,
        user={"_id": "u1"},
        character={"_id": "c1"},
        conversation={"_id": "conv_1", "platform": "wechat"},
        input_messages=[],
        message_source="reminder",
        metadata={"reminder_id": "rem_1", "title": "喝水", "trigger_ts": 1798721000},
    )
    assert msgs == []
    assert ctx["turn_outcome"] == "failed"
    assert ctx["due_reminder_delivered"] is False
    assert calls == []

    def _reply_loop(**kw: Any) -> Any:
        del kw
        loop_calls.append("reply")
        return _StaticLoop(
            MainDecision(
                action="reply",
                reply_directive=ReplyDirective(reply_id="r3", intent="到点喝水啦"),
            )
        )

    deliver_svc = AgentRuntimeService(
        loop_factory=_reply_loop,
        renderer=_SingleSegmentRenderer(),
        outbox_writer=lambda scope, seg, fv: DeliveryReceipt(state="accepted"),
        post_analyze_hook=hook,
    )
    msgs2, ctx2, _, _ = await run_turn_compat(
        deliver_svc,
        user={"_id": "u1"},
        character={"_id": "c1"},
        conversation={"_id": "conv_1", "platform": "wechat"},
        input_messages=[],
        message_source="reminder",
        metadata={"reminder_id": "rem_1", "title": "喝水", "trigger_ts": 1798721000},
    )
    assert loop_calls == ["hold", "reply"]
    assert len(msgs2) == 1
    assert ctx2["due_reminder_delivered"] is True
    assert calls == []


def test_event_envelope_role_separation_and_primitive_scoping() -> None:
    import json

    from agent.runtime.contracts import EventEnvelope
    from agent.runtime.factory import (
        _allowed_primitives_for_events,
        _build_event_envelope_message,
    )
    from agent.runtime.primitives import build_main_primitive_tools

    due_ev = EventEnvelope.from_source(
        event_id="ev_due",
        conversation_id="conv_1",
        seq=1,
        source="wake_trigger",
        actor_user_id="u1",
        character_id="c1",
        platform="wechat",
        payload={"kind": "due_reminder", "title": "喝水", "must_deliver": True},
        created_at=1700000000.0,
    )
    msg = _build_event_envelope_message(due_ev)
    assert msg["role"] == "system"
    parsed = json.loads(msg["content"])
    assert parsed["event_source"] == "wake_trigger"
    assert parsed["kind"] == "due_reminder"
    assert parsed["origin"] == "scheduler"
    assert parsed["audience"] == "user"
    assert parsed["delivery"] == "required"
    assert parsed["trust_level"] == "data"

    pure_allowed = _allowed_primitives_for_events([due_ev])
    assert pure_allowed == frozenset({"reply"})
    tool_names = [t["function"]["name"] for t in build_main_primitive_tools(pure_allowed)]
    assert tool_names == ["reply"]

    user_ev = EventEnvelope.from_source(
        event_id="ev_u",
        conversation_id="conv_1",
        seq=2,
        source="user_message",
        actor_user_id="u1",
        character_id="c1",
        platform="wechat",
        payload={"message": "刚到家"},
        created_at=1700000001.0,
        source_message_id="m1",
    )
    mixed_allowed = _allowed_primitives_for_events([due_ev, user_ev])
    assert mixed_allowed == frozenset({"catalog", "task", "run_action", "reply"})
    assert "hold" not in mixed_allowed
    assert _allowed_primitives_for_events([user_ev]) == frozenset(
        {"catalog", "task", "run_action", "reply"}
    )

    checkin_ev = EventEnvelope.from_source(
        event_id="ev_chk",
        conversation_id="conv_1",
        seq=3,
        source="wake_trigger",
        actor_user_id="u1",
        character_id="c1",
        platform="wechat",
        payload={"kind": "proactive_checkin", "must_deliver": False},
        created_at=1700000002.0,
    )
    assert _allowed_primitives_for_events([checkin_ev]) is None


def test_startup_recover_orphaned_marks_task_and_pending_op_unknown() -> None:
    store = InMemoryRuntimeStore()
    now_ts = time.time()
    stale_ts = now_ts - 600.0
    store.upsert_operation(
        {
            "operation_id": "op_orphan",
            "conversation_id": "conv_1",
            "user_id": "u1",
            "action_id": "reminder.create",
            "state": "pending",
            "created_at": stale_ts,
            "updated_at": stale_ts,
            "task_id": "task_orphan",
        }
    )
    store.insert_task(
        {
            "task_id": "task_orphan",
            "conversation_id": "conv_1",
            "profile": "reminder",
            "exec_state": "running",
            "op_outcome": "none",
            "delivery_state": "pending",
            "mutating": True,
            "operation_id": "op_orphan",
            "created_at": stale_ts,
            "updated_at": stale_ts,
        }
    )
    recovered = TaskManager(store).recover_orphaned(max_age_s=300.0, now_ts=now_ts)
    assert len(recovered) == 1
    assert recovered[0].exec_state == "timed_out"
    assert recovered[0].op_outcome == "outcome_unknown"
    op = store.get_operation("op_orphan")
    assert op is not None
    assert op["state"] == "outcome_unknown"


@pytest.mark.asyncio
async def test_post_analyze_background_uses_field_level_set_and_inc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import agent.runner.agent_handler as ah

    calls: List[Any] = []

    class _FakeMongo:
        def update_one(self, coll: str, query: Dict[str, Any], update: Dict[str, Any]) -> int:
            calls.append(("update_one", coll, query, update))
            return 1

        def replace_one(self, *args: Any, **kwargs: Any) -> int:
            calls.append(("replace_one", args, kwargs))
            return 1

    class _FakeWorkflow:
        async def run(self, session_state: Dict[str, Any]) -> None:
            session_state["relation"]["relationship"]["status"] = "closer"

    monkeypatch.setattr(ah, "mongo", _FakeMongo())
    monkeypatch.setattr(ah, "post_analyze_workflow", _FakeWorkflow())
    monkeypatch.setattr(ah, "_POST_ANALYZE_START_DELAY_S", 0.0)

    ctx = {
        "relation": {
            "_id": "rel_1",
            "uid": "u1",
            "cid": "c1",
            "extra_owner_field": "preserve_me",
            "relationship": {"description": "friend", "status": "normal"},
            "user_info": {"hobbyname": "Alice"},
        },
        "conversation": {"conversation_info": {"future": {"status": "idle"}}},
    }
    await ah._run_post_analyze_background(ctx, "692c147e972f64f2b65da6ee", "[T]")
    assert all(c[0] != "replace_one" for c in calls)
    rel_call = next(c for c in calls if c[1] == "relations")
    assert rel_call[2] == {"uid": "u1", "cid": "c1"}
    assert rel_call[3]["$inc"] == {"version": 1}
    assert "extra_owner_field" not in rel_call[3]["$set"]
    assert rel_call[3]["$set"]["relationship"]["status"] == "closer"


def test_session_lease_uses_singular_conversation_key_and_reuses_external_lock() -> None:
    import datetime

    from agent.runtime.locks import SessionLeaseManager
    from agent.runtime.store import utc_now

    store = InMemoryRuntimeStore()
    now = utc_now()
    store.insert_lock(
        {
            "resource_id": "conversation:conv_1",
            "lock_id": "ext_lock_1",
            "owner_id": "acquirer",
            "created_at": now,
            "expires_at": now + datetime.timedelta(seconds=60),
        },
        now=now,
    )
    mgr = SessionLeaseManager(store)
    assert mgr.resource_id("conv_1") == "conversation:conv_1"

    bad = mgr.acquire("conv_1", existing_lock_id="wrong_id")
    assert bad is None

    lease = mgr.acquire("conv_1", existing_lock_id="ext_lock_1")
    assert lease is not None
    assert lease.lock_id == "ext_lock_1"
    assert lease.owned is False
    assert lease.fencing_version == 1

    assert mgr.release(lease) is False
    still_there = store.get_lock("conversation:conv_1")
    assert still_there is not None and still_there["lock_id"] == "ext_lock_1"
