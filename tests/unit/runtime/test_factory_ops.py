import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from agent.runtime.contracts import (
    ALL_ACTION_CLASSES,
    ScopeContext,
    TaskBrief,
    TurnState,
)
from agent.runtime.factory import (
    _derive_op_targets,
    _enrich_reminder_times,
    _format_snapshot_summary,
    _make_reminder_llm_runner,
)
from agent.runtime.profiles.reminder_profile import (
    ReminderExecutionSession,
    build_reminder_profile,
)
from agent.runtime.store import InMemoryRuntimeStore


def _make_scope(tz: str = "Europe/Berlin") -> ScopeContext:
    now = 1798721000
    return ScopeContext(
        turn_id="turn_1",
        conversation_id="conv_1",
        user_id="user_1",
        character_id="char_coke",
        actor_user_id="user_1",
        platform="wechat",
        message_source="user",
        user_timezone=tz,
        message_ts=now,
        reference_now_ts=now,
        locale="zh-CN",
        logical_turn_key="ltk_1",
        source_message_ids=("msg_1",),
        trust_level="instruction",
        allowed_action_classes=ALL_ACTION_CLASSES,
        monotonic_deadline=time.monotonic() + 30.0,
    )


class _StubCompletionClient:
    def __init__(self, responses: List[Any]) -> None:
        self._responses = list(responses)
        self.chat = SimpleNamespace(
            completions=SimpleNamespace(create=self._create)
        )

    async def _create(self, **kwargs: Any) -> Any:
        del kwargs
        return self._responses.pop(0)


def _tool_response(name: str, args: Dict[str, Any], call_id: str = "tc_1") -> Any:
    tc = SimpleNamespace(
        id=call_id,
        type="function",
        function=SimpleNamespace(
            name=name, arguments=json.dumps(args, ensure_ascii=False)
        ),
    )
    msg = SimpleNamespace(content="", tool_calls=[tc])
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=None)


def _text_response(text: str) -> Any:
    msg = SimpleNamespace(content=text, tool_calls=[])
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=None)


def test_enrich_reminder_times_formats_items_and_reminders() -> None:
    payload = {
        "ok": True,
        "reminders": [
            {"reminder_id": "r1", "title": "喝水", "next_trigger_time": 1798721000},
            {"reminder_id": "r2", "title": "已带时间", "display_time": "custom"},
        ],
    }
    enriched = _enrich_reminder_times(payload, "Asia/Shanghai")
    assert enriched["reminders"][0]["display_time"]
    assert "display_time" not in payload["reminders"][0]
    assert enriched["reminders"][1]["display_time"] == "custom"


def test_format_snapshot_summary_uses_short_id_and_formatted_when() -> None:
    class _FakeDao:
        def find_reminders_by_user(self, user_id: str, status: str = "active") -> List[Dict[str, Any]]:
            del user_id, status
            return [
                {
                    "reminder_id": "3d98bb20-e6a0-4b19-8605-47572d598e5b",
                    "title": "喝水",
                    "next_trigger_time": 1798721000,
                }
            ]

    scope = _make_scope("Europe/Berlin")
    sess = ReminderExecutionSession(
        scope,
        TurnState(user_timezone="Europe/Berlin"),
        reminder_dao_factory=lambda: _FakeDao(),
    )
    text = _format_snapshot_summary(sess)
    assert text.splitlines()[0] == "Active reminders snapshot (use short id for delete/update):"
    assert "id=3d98bb20 " in text
    assert "3d98bb20-e6a0" not in text
    assert "time=2026年12月31日" in text


def test_derive_op_targets_separates_creates_and_batches() -> None:
    assert _derive_op_targets("create", {"title": "喝水"}, ()) == ("喝水",)
    assert _derive_op_targets("create", {"title": "散步"}, ()) == ("散步",)
    assert _derive_op_targets("delete", {"target_id": "abc12345"}, ()) == ("abc12345",)
    assert _derive_op_targets(
        "batch",
        {"operations": [{"action": "create", "title": "喝水"}]},
        (),
    ) == ("create:喝水",)


def test_execute_action_serializes_list_status_and_batch_operations() -> None:
    captured: Dict[str, Any] = {}

    class _FakeService:
        def filter(self, **kwargs: Any) -> Dict[str, Any]:
            captured["status"] = kwargs.get("status")
            return {"ok": True, "reminders": [], "count": 0}

        def batch(self, **kwargs: Any) -> Dict[str, Any]:
            captured["operations"] = kwargs.get("operations")
            return {"ok": True, "succeeded": 1, "failed": 0, "results": []}

    scope = _make_scope()
    sess = ReminderExecutionSession(
        scope,
        TurnState(user_timezone="Europe/Berlin"),
        service_factory=lambda s, t: _FakeService(),
    )
    f_out = sess.execute_action("filter", status=["active"])
    assert f_out["ok"] is True
    assert json.loads(captured["status"]) == ["active"]

    b_out = sess.execute_action(
        "batch",
        operations=[{"action": "create", "title": "喝水"}],
    )
    assert b_out["ok"] is True
    assert captured["operations"] == [{"action": "create", "title": "喝水"}]


@pytest.mark.asyncio
async def test_reminder_llm_runner_records_failed_and_unknown_without_stranded_pending() -> None:
    store = InMemoryRuntimeStore()
    scope = _make_scope()
    brief = TaskBrief(
        task_id="task_1",
        profile="reminder",
        goal="batch create",
        inputs={},
        context_tail=(),
        wait_mode="sync",
        operation_id="op_1",
    )

    class _FakeDao:
        def find_reminders_by_user(self, user_id: str, status: str = "active") -> List[Dict[str, Any]]:
            del user_id, status
            return []

    class _TypeErrorService:
        def batch(self, **kwargs: Any) -> Dict[str, Any]:
            del kwargs
            raise TypeError("bad operations")

    client = _StubCompletionClient(
        [
            _tool_response(
                "reminder_action",
                {"action": "batch", "params": {"operations": [{"action": "create", "title": "喝水"}]}},
            ),
            _text_response('{"status": "failed"}'),
        ]
    )
    runner = _make_reminder_llm_runner(
        model=SimpleNamespace(
            id="deepseek-v4-flash",
            extra_body=None,
            temperature=None,
            max_tokens=1024,
        ),
        store=store,
        client=client,
    )
    sess = ReminderExecutionSession(
        scope,
        TurnState(user_timezone="Europe/Berlin"),
        service_factory=lambda s, t: _TypeErrorService(),
        reminder_dao_factory=lambda: _FakeDao(),
    )
    report = await runner(build_reminder_profile(), sess, brief, asyncio.Event())
    assert report.op_outcome == "failed"
    assert report.mutated is False
    ops = store.list_operations(conversation_id="conv_1")
    assert len(ops) == 1
    assert ops[0]["state"] == "failed"

    store_unknown = InMemoryRuntimeStore()

    class _RuntimeErrorService:
        def batch(self, **kwargs: Any) -> Dict[str, Any]:
            del kwargs
            raise RuntimeError("db dropped")

    client_u = _StubCompletionClient(
        [
            _tool_response(
                "reminder_action",
                {"action": "batch", "params": {"operations": [{"action": "create", "title": "喝水"}]}},
            ),
            _text_response('{"status": "unknown"}'),
        ]
    )
    runner_u = _make_reminder_llm_runner(
        model=SimpleNamespace(
            id="deepseek-v4-flash",
            extra_body=None,
            temperature=None,
            max_tokens=1024,
        ),
        store=store_unknown,
        client=client_u,
    )
    sess_u = ReminderExecutionSession(
        scope,
        TurnState(user_timezone="Europe/Berlin"),
        service_factory=lambda s, t: _RuntimeErrorService(),
        reminder_dao_factory=lambda: _FakeDao(),
    )
    report_u = await runner_u(build_reminder_profile(), sess_u, brief, asyncio.Event())
    assert report_u.op_outcome == "outcome_unknown"
    ops_u = store_unknown.list_operations(conversation_id="conv_1")
    assert ops_u[0]["state"] == "outcome_unknown"


@pytest.mark.asyncio
async def test_reminder_llm_runner_batch_all_failed_and_delete_all_kwargs() -> None:
    store = InMemoryRuntimeStore()
    scope = _make_scope()
    brief = TaskBrief(
        task_id="task_2",
        profile="reminder",
        goal="delete all",
        inputs={},
        context_tail=(),
        wait_mode="sync",
        operation_id="op_2",
    )

    class _FakeDao:
        def find_reminders_by_user(self, user_id: str, status: str = "active") -> List[Dict[str, Any]]:
            del user_id, status
            return [{"reminder_id": "id1", "title": "喝水", "next_trigger_time": 1798721000}]

        def delete_reminders_by_ids_archived(
            self,
            user_id: str,
            expected_ids: List[str],
            *,
            reason: str = "user_delete_all",
            verify_exact_set: bool = True,
        ) -> Dict[str, Any]:
            del user_id, reason, verify_exact_set
            return {"ok": True, "deleted_count": len(expected_ids)}

    class _AllFailBatchService:
        def batch(self, **kwargs: Any) -> Dict[str, Any]:
            del kwargs
            return {"ok": True, "succeeded": 0, "failed": 1, "results": [{"ok": False}]}

    client = _StubCompletionClient(
        [
            _tool_response(
                "reminder_action",
                {"action": "batch", "params": {"operations": [{"action": "create", "title": "x"}]}},
                call_id="tc_batch",
            ),
            _tool_response(
                "delete_all_reminders",
                {"expected_ids": ["id1"], "confirm_all": True, "reason": "user_confirmed"},
                call_id="tc_del",
            ),
            _text_response('{"status": "done"}'),
        ]
    )
    runner = _make_reminder_llm_runner(
        model=SimpleNamespace(
            id="deepseek-v4-flash",
            extra_body=None,
            temperature=None,
            max_tokens=1024,
        ),
        store=store,
        client=client,
    )
    sess = ReminderExecutionSession(
        scope,
        TurnState(user_timezone="Europe/Berlin"),
        service_factory=lambda s, t: _AllFailBatchService(),
        reminder_dao_factory=lambda: _FakeDao(),
    )
    report = await runner(build_reminder_profile(), sess, brief, asyncio.Event())
    assert report.op_outcome == "partial"
    assert report.mutated is True
    states = {op["action_id"]: op["state"] for op in store.list_operations(conversation_id="conv_1")}
    assert states == {"reminder.batch": "failed", "reminder.delete_all": "committed"}


@pytest.mark.asyncio
async def test_main_loop_adapter_handles_reply_and_hold_primitives() -> None:
    from agent.runtime.contracts import EventEnvelope
    from agent.runtime.factory import _MainLoopAdapter
    from agent.runtime.profiles.main_profile import build_main_profile
    from agent.runtime.registry import CapabilityRegistry

    scope = _make_scope()
    model = SimpleNamespace(
        id="deepseek-v4-flash",
        extra_body=None,
        temperature=None,
        max_tokens=1024,
    )
    due_ev = EventEnvelope.from_source(
        event_id="ev_1",
        conversation_id="conv_1",
        seq=1,
        source="wake_trigger",
        actor_user_id="user_1",
        character_id="char_1",
        platform="wechat",
        payload={"kind": "due_reminder", "title": "喝水", "must_deliver": True},
        created_at=1700000000.0,
    )
    reply_adapter = _MainLoopAdapter(
        model=model,
        profile=build_main_profile(""),
        scope=scope,
        turn_state=TurnState(user_timezone="Asia/Shanghai"),
        gate=None,
        spawn=None,
        registry=CapabilityRegistry(),
        inbox=None,
        events=[due_ev],
        conversation={"conversation_info": {"chat_history": []}},
        client=_StubCompletionClient(
            [
                _tool_response(
                    "reply",
                    {
                        "intent": "Deliver due 喝水 reminder",
                        "verified_facts": [{"title": "喝水"}],
                        "must_mention": ["喝水"],
                    },
                    call_id="tc_reply",
                )
            ]
        ),
    )
    reply_decision = await reply_adapter.run([due_ev])
    assert reply_decision.action == "reply"
    assert reply_decision.reply_directive is not None
    assert reply_decision.reply_directive.intent == "Deliver due 喝水 reminder"
    assert reply_decision.reply_directive.verified_facts == [{"title": "喝水"}]
    assert reply_decision.reply_directive.must_mention == ["喝水"]

    hold_adapter = _MainLoopAdapter(
        model=model,
        profile=build_main_profile(""),
        scope=scope,
        turn_state=TurnState(user_timezone="Asia/Shanghai"),
        gate=None,
        spawn=None,
        registry=CapabilityRegistry(),
        inbox=None,
        events=[],
        conversation={"conversation_info": {"chat_history": []}},
        client=_StubCompletionClient(
            [
                _tool_response(
                    "hold",
                    {"reason": "quiet_checkin"},
                    call_id="tc_hold",
                )
            ]
        ),
    )
    hold_decision = await hold_adapter.run([])
    assert hold_decision.action == "hold"
    assert hold_decision.hold_reason == "quiet_checkin"
