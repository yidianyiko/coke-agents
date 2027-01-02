import asyncio
from types import SimpleNamespace
from typing import Any, AsyncIterator, Dict, List, Optional

import pytest

from agent.runtime.contracts import (
    ACTION_CLASS_READ,
    ACTION_CLASS_WRITE_REMINDER,
    DeliveryReceipt,
    EventEnvelope,
    RenderedSegment,
    ReplyDirective,
    ScopeContext,
    TaskBrief,
    TaskReport,
    TurnState,
)
from agent.runtime.profiles.main_profile import build_main_profile
from agent.runtime.runner_adapter import run_turn_compat
from agent.runtime.service import MainDecision, AgentRuntimeService


class _FakeLeaseManager:
    def __init__(self, *, fencing_version: int = 1, valid_fencing: bool = True) -> None:
        self.fencing_version = fencing_version
        self.valid_fencing = valid_fencing
        self.acquired: List[tuple[str, str]] = []
        self.released: List[tuple[str, str]] = []
        self.renewed: List[tuple[str, str]] = []

    async def acquire(self, conversation_id: str, owner_id: str) -> Dict[str, Any]:
        self.acquired.append((conversation_id, owner_id))
        return {"owner_id": owner_id, "fencing_version": self.fencing_version}

    async def renew(self, conversation_id: str, owner_id: str) -> bool:
        self.renewed.append((conversation_id, owner_id))
        return True

    async def verify_fencing(self, conversation_id: str, fencing_version: int) -> bool:
        return self.valid_fencing and fencing_version == self.fencing_version

    async def release(self, conversation_id: str, owner_id: str) -> None:
        self.released.append((conversation_id, owner_id))


class _FakeInbox:
    def __init__(self, latest: int = 1) -> None:
        self._latest = latest
        self.acked: List[tuple[str, List[str]]] = []

    async def latest_seq(self, conversation_id: str) -> int:
        return self._latest

    async def ack_events(self, conversation_id: str, event_ids: List[str]) -> None:
        self.acked.append((conversation_id, list(event_ids)))


class _FakeCollection:
    def __init__(self, *, matched_count: int = 1, modified_count: int = 1) -> None:
        self.calls: List[tuple[Dict[str, Any], Dict[str, Any]]] = []
        self.matched_count = matched_count
        self.modified_count = modified_count

    def update_one(self, query: Dict[str, Any], update: Dict[str, Any]) -> SimpleNamespace:
        self.calls.append((query, update))
        return SimpleNamespace(
            matched_count=self.matched_count,
            modified_count=self.modified_count,
        )


def test_build_main_profile_separates_decisions_from_persona() -> None:
    profile = build_main_profile("reminder: manage reminders and timezone")
    assert profile.name == "main"
    assert profile.can_reply_user is True
    assert profile.can_manage_tasks is True
    assert "ZERO persona" in profile.system_prompt
    assert "user_message" in profile.system_prompt
    assert "due_reminder" in profile.system_prompt
    assert "proactive_checkin" in profile.system_prompt
    assert "task_report" in profile.system_prompt
    assert "external_data" in profile.system_prompt
    assert "Mixed batches" in profile.system_prompt
    assert "profile='reminder'" in profile.system_prompt
    assert "set_user_timezone FIRST" in profile.system_prompt
    assert "reminder: manage reminders and timezone" in profile.system_prompt


async def test_end_to_end_user_turn_stream_and_outbox() -> None:
    lease_manager = _FakeLeaseManager(fencing_version=7)
    inbox = _FakeInbox(latest=1)
    outbox_calls: List[tuple[str, Optional[int]]] = []
    post_analyze_calls: List[str] = []

    async def reminder_runner(
        scope: ScopeContext,
        turn_state: TurnState,
        brief: TaskBrief,
        abort: asyncio.Event,
    ) -> TaskReport:
        assert ACTION_CLASS_WRITE_REMINDER in scope.allowed_action_classes
        assert ACTION_CLASS_READ in scope.allowed_action_classes
        return TaskReport(
            task_id=brief.task_id,
            profile="reminder",
            exec_state="completed",
            op_outcome="succeeded",
            facts=[{"action": "query", "status": "ok", "items": [{"title": "drink water"}]}],
            mutated=False,
            operation_id=brief.operation_id,
        )

    class _FakeMainLoop:
        def __init__(self, spawn, scope, turn_state, **kwargs: Any) -> None:
            self._spawn = spawn
            self._scope = scope
            self._turn_state = turn_state

        async def run(self, events: List[EventEnvelope]) -> MainDecision:
            assert events[0].trust_level == "instruction"
            brief = TaskBrief(
                task_id="task_rem_1",
                profile="reminder",
                goal="List active reminders",
                inputs={"action": "filter"},
                context_tail=(),
                wait_mode="sync",
                operation_id="op_rem_1",
            )
            report = await self._spawn(
                brief, frozenset({ACTION_CLASS_READ, ACTION_CLASS_WRITE_REMINDER})
            )
            directive = ReplyDirective(
                reply_id="reply_1",
                intent="report_reminders",
                verified_facts=report.facts,
                must_not_claim=["internal ids"],
            )
            return MainDecision(
                action="reply",
                reply_directive=directive,
                task_reports=[report],
            )

    async def fake_renderer(
        directive: ReplyDirective, context: Dict[str, Any]
    ) -> AsyncIterator[RenderedSegment]:
        assert directive.verified_facts[0]["items"][0]["title"] == "drink water"
        yield RenderedSegment(
            reply_id=directive.reply_id,
            segment_id="seg_1",
            message_type="text",
            content="You have one reminder: drink water.",
        )
        yield RenderedSegment(
            reply_id=directive.reply_id,
            segment_id="seg_2",
            message_type="text",
            content="Ping me if you want to move it.",
        )

    async def fake_outbox(
        scope: ScopeContext, segment: RenderedSegment, fencing_version: Optional[int]
    ) -> DeliveryReceipt:
        outbox_calls.append((segment.segment_id, fencing_version))
        return DeliveryReceipt(state="accepted", api_code="1000")

    async def fake_post_analyze(scope: ScopeContext, state: TurnState, result: Any) -> None:
        post_analyze_calls.append(result.outcome)

    service = AgentRuntimeService(
        loop_factory=_FakeMainLoop,
        inbox=inbox,
        lease_manager=lease_manager,
        renderer=fake_renderer,
        outbox_writer=fake_outbox,
        post_analyze_hook=fake_post_analyze,
        subagent_runners={"reminder": reminder_runner},
    )

    event = EventEnvelope.from_source(
        event_id="ev_1",
        conversation_id="conv_1",
        seq=1,
        source="user_message",
        actor_user_id="user_1",
        character_id="char_coke",
        platform="wechat",
        payload={"message": "what reminders do I have?"},
        created_at=1700000000.0,
        source_message_id="msg_1",
    )

    result = await service.run_turn(
        events=[event],
        user={"_id": "user_1", "timezone": "Asia/Shanghai"},
        character={"_id": "char_coke"},
        conversation={"_id": "conv_1", "platform": "wechat"},
    )

    assert result.outcome == "delivered"
    assert len(result.rendered_segments) == 2
    assert outbox_calls == [("seg_1", 7), ("seg_2", 7)]
    assert len(inbox.acked) == 1
    assert inbox.acked[0] == ("conv_1", ["ev_1"])
    assert post_analyze_calls == ["delivered"]
    assert len(lease_manager.acquired) == 1
    assert len(lease_manager.released) == 1


async def test_due_reminder_goes_through_main_loop_and_cannot_be_held() -> None:
    loop_events_seen: List[List[EventEnvelope]] = []

    class _HoldLoop:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def run(self, events: List[EventEnvelope]) -> MainDecision:
            loop_events_seen.append(list(events))
            assert events[0].trust_level == "data"
            return MainDecision(action="hold", hold_reason="quiet")

    due_event = EventEnvelope.from_source(
        event_id="ev_rem",
        conversation_id="conv_1",
        seq=1,
        source="wake_trigger",
        actor_user_id="user_1",
        character_id="char_coke",
        platform="wechat",
        payload={
            "kind": "due_reminder",
            "reminder_id": "r1",
            "title": "喝水",
            "must_deliver": True,
        },
        created_at=1700000000.0,
    )

    hold_service = AgentRuntimeService(
        loop_factory=_HoldLoop,
        inbox=_FakeInbox(latest=1),
        lease_manager=_FakeLeaseManager(fencing_version=1),
    )
    hold_result = await hold_service.run_turn(
        events=[due_event],
        user={"_id": "user_1"},
        character={"_id": "char_coke"},
        conversation={"_id": "conv_1", "platform": "wechat"},
        metadata={"reminder_id": "r1", "message_source": "reminder"},
    )
    assert len(loop_events_seen) == 1
    assert hold_result.outcome == "failed"
    assert hold_result.error == "due_reminder_cannot_be_held"
    assert hold_result.due_reminder_delivered is False

    mixed_seen: List[str] = []
    post_analyze_calls: List[str] = []

    class _MixedLoop:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def run(self, events: List[EventEnvelope]) -> MainDecision:
            mixed_seen.extend(ev.source for ev in events)
            return MainDecision(
                action="reply",
                reply_directive=ReplyDirective(
                    reply_id="reply_mixed",
                    intent="Answer the user and deliver the due reminder.",
                    verified_facts=[{"title": "喝水"}],
                ),
            )

    async def _renderer(
        directive: ReplyDirective, context: Dict[str, Any]
    ) -> AsyncIterator[RenderedSegment]:
        del context
        yield RenderedSegment(
            reply_id=directive.reply_id,
            segment_id="seg_mixed_1",
            message_type="text",
            content="顺便提醒你喝水啦～",
        )

    async def _post_hook(scope: ScopeContext, state: TurnState, res: Any) -> None:
        del scope, state
        post_analyze_calls.append(res.outcome)

    user_event = EventEnvelope.from_source(
        event_id="ev_user",
        conversation_id="conv_1",
        seq=2,
        source="user_message",
        actor_user_id="user_1",
        character_id="char_coke",
        platform="wechat",
        payload={"message": "我刚下班"},
        created_at=1700000001.0,
        source_message_id="msg_u1",
    )
    mixed_service = AgentRuntimeService(
        loop_factory=_MixedLoop,
        inbox=_FakeInbox(latest=2),
        lease_manager=_FakeLeaseManager(fencing_version=2),
        renderer=_renderer,
        post_analyze_hook=_post_hook,
    )
    mixed_result = await mixed_service.run_turn(
        events=[due_event, user_event],
        user={"_id": "user_1"},
        character={"_id": "char_coke"},
        conversation={"_id": "conv_1", "platform": "wechat"},
    )
    assert mixed_seen == ["wake_trigger", "user_message"]
    assert mixed_result.outcome == "delivered"
    assert mixed_result.due_reminder_delivered is True
    assert post_analyze_calls == ["delivered"]


async def test_stale_event_stops_stream_between_segments() -> None:
    inbox = _FakeInbox(latest=1)
    sent_segments: List[str] = []

    class _ReplyLoop:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def run(self, events: List[EventEnvelope]) -> MainDecision:
            return MainDecision(
                action="reply",
                reply_directive=ReplyDirective(reply_id="r1", intent="greet"),
            )

    async def renderer(directive: ReplyDirective, context: Dict[str, Any]):
        yield RenderedSegment(reply_id="r1", segment_id="s1", message_type="text", content="hi")
        inbox._latest = 2
        yield RenderedSegment(reply_id="r1", segment_id="s2", message_type="text", content="second")

    async def outbox(scope: ScopeContext, segment: RenderedSegment, fencing_version: Optional[int]):
        sent_segments.append(segment.segment_id)
        return DeliveryReceipt(state="accepted")

    service = AgentRuntimeService(
        loop_factory=_ReplyLoop,
        inbox=inbox,
        lease_manager=_FakeLeaseManager(fencing_version=3),
        renderer=renderer,
        outbox_writer=outbox,
    )

    event = EventEnvelope.from_source(
        event_id="ev_1",
        conversation_id="conv_1",
        seq=1,
        source="user_message",
        actor_user_id="u1",
        character_id="c1",
        platform="wechat",
        payload={"message": "hi"},
        created_at=1700000000.0,
        source_message_id="m1",
    )

    result = await service.run_turn(
        events=[event],
        user={"_id": "u1"},
        character={"_id": "c1"},
        conversation={"_id": "conv_1", "platform": "wechat"},
    )

    assert result.outcome == "stale"
    assert result.is_rollback is True
    assert sent_segments == ["s1"]


async def test_runner_adapter_compat_tuple_contract() -> None:

    class _ReplyLoop:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def run(self, events: List[EventEnvelope]) -> MainDecision:
            return MainDecision(
                action="reply",
                reply_directive=ReplyDirective(reply_id="r_compat", intent="remind"),
            )

    async def renderer(directive: ReplyDirective, context: Dict[str, Any]):
        yield RenderedSegment(
            reply_id=directive.reply_id,
            segment_id="seg_c1",
            message_type="text",
            content="Time to stretch!",
        )

    async def outbox(scope: ScopeContext, segment: RenderedSegment, fencing_version: Optional[int]):
        return DeliveryReceipt(state="delivered")

    service = AgentRuntimeService(
        loop_factory=_ReplyLoop,
        renderer=renderer,
        outbox_writer=outbox,
    )

    resp_messages, context, is_rollback, is_content_blocked = await run_turn_compat(
        service,
        user={"_id": "u1", "timezone": "Asia/Shanghai"},
        character={"_id": "char_coke"},
        conversation={"_id": "conv_1", "platform": "wechat"},
        input_messages=[{"_id": "m1", "message": "hello"}],
        message_source="reminder",
        metadata={"reminder_id": "rem_1", "trigger_ts": 1700000000},
        lock_id="lock_1",
        conversation_id="conv_1",
    )

    assert isinstance(resp_messages, list)
    assert len(resp_messages) == 1
    assert resp_messages[0]["type"] == "text"
    assert resp_messages[0]["content"] == "Time to stretch!"
    assert resp_messages[0]["receipt_state"] == "delivered"
    assert isinstance(context, dict)
    assert context["due_reminder_delivered"] is True
    assert context["message_source"] == "reminder"
    assert is_rollback is False
    assert is_content_blocked is False


async def test_post_analyze_field_update_uses_set_and_skips_reminder_turns() -> None:
    rel_col = _FakeCollection()
    conv_col = _FakeCollection()
    service = AgentRuntimeService(
        loop_factory=lambda **kwargs: None,
        relation_collection=rel_col,
        conversation_collection=conv_col,
    )

    skipped = await service.post_analyze_field_update(
        relation_id="rel_1",
        conversation_id="conv_1",
        relation_updates={"user_info.city": "Berlin"},
        future_updates={"action": "checkin"},
        expected_version=2,
        message_source="reminder",
    )
    assert skipped["skipped"] is True
    assert skipped["reason"] == "reminder_turn_skip"
    assert rel_col.calls == []
    assert conv_col.calls == []

    updated = await service.post_analyze_field_update(
        relation_id="rel_1",
        conversation_id="conv_1",
        relation_updates={"user_info.city": "Berlin", "style_directives": ["concise"]},
        future_updates={"action": "checkin", "timestamp": 1700009999},
        expected_version=2,
        message_source="user",
    )
    assert updated["ok"] is True
    assert updated["updated_relation"] is True
    assert updated["updated_future"] is True
    assert rel_col.calls[0][0] == {"_id": "rel_1", "version": 2}
    assert rel_col.calls[0][1] == {
        "$set": {"user_info.city": "Berlin", "style_directives": ["concise"]},
        "$inc": {"version": 1},
    }
    assert conv_col.calls[0][0] == {
        "_id": "conv_1",
        "conversation_info.future.version": 2,
    }
    assert conv_col.calls[0][1] == {
        "$set": {
            "conversation_info.future.action": "checkin",
            "conversation_info.future.timestamp": 1700009999,
        },
        "$inc": {"conversation_info.future.version": 1},
    }

    with pytest.raises(ValueError):
        await service.post_analyze_field_update(
            relation_id="rel_1",
            relation_updates={"unauthorized_root": "boom"},
            message_source="user",
        )
