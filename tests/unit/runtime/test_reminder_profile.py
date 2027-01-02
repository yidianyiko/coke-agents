import asyncio
import sys
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from agent.runtime.contracts import (
    ACTION_CLASS_READ,
    ACTION_CLASS_RESEARCH,
    ACTION_CLASS_WRITE_REMINDER,
    ACTION_CLASS_WRITE_TIMEZONE,
    ScopeContext,
    TaskBrief,
    TurnState,
)
from agent.runtime.profiles.history_tool import fetch_history_page
from agent.runtime.profiles.reminder_profile import (
    ReminderExecutionSession,
    build_reminder_profile,
    make_reminder_runner,
    normalize_reminder_doc,
)
from agent.runtime.profiles.research_profile import (
    build_research_profile,
    make_research_runner,
)
from dao.reminder_dao import ReminderDAO


class _FakeCollection:
    def __init__(self, docs: Optional[List[Dict[str, Any]]] = None) -> None:
        self.docs: Dict[str, Dict[str, Any]] = {}
        for doc in docs or []:
            self.docs[str(doc["reminder_id"])] = dict(doc)

    def find(self, query: Dict[str, Any]) -> "_FakeCursor":
        matched: List[Dict[str, Any]] = []
        for doc in self.docs.values():
            if self._matches(doc, query):
                matched.append(dict(doc))
        return _FakeCursor(matched)

    def find_one(self, query: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        for doc in self.docs.values():
            if self._matches(doc, query):
                return dict(doc)
        return None

    def replace_one(
        self, query: Dict[str, Any], replacement: Dict[str, Any], upsert: bool = False
    ) -> SimpleNamespace:
        rid = str(replacement.get("reminder_id") or query.get("reminder_id") or "")
        if rid in self.docs or upsert:
            self.docs[rid] = dict(replacement)
            return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)

    def update_one(
        self, query: Dict[str, Any], update: Dict[str, Any]
    ) -> SimpleNamespace:
        for rid, doc in self.docs.items():
            if self._matches(doc, query):
                for key, val in (update.get("$set") or {}).items():
                    doc[key] = val
                return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)

    def delete_one(self, query: Dict[str, Any]) -> SimpleNamespace:
        for rid, doc in list(self.docs.items()):
            if self._matches(doc, query):
                del self.docs[rid]
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    @staticmethod
    def _matches(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
        for key, value in query.items():
            if doc.get(key) != value:
                return False
        return True


class _FakeCursor:
    def __init__(self, rows: List[Dict[str, Any]]) -> None:
        self._rows = rows

    def sort(self, field_name: str, direction: int = 1) -> "_FakeCursor":
        self._rows.sort(
            key=lambda d: (d.get(field_name) is None, d.get(field_name) or 0),
            reverse=(direction < 0),
        )
        return self

    def __iter__(self):
        return iter(self._rows)


def _make_fake_reminder_dao(docs: List[Dict[str, Any]]) -> ReminderDAO:
    dao = object.__new__(ReminderDAO)
    dao.collection = _FakeCollection(docs)
    dao.archive = _FakeCollection([])
    return dao


def _make_scope(
    *,
    user_id: str = "u1",
    conversation_id: str = "c1",
    timezone: str = "Asia/Shanghai",
    reference_now_ts: int = 1700000000,
    allowed_action_classes: Optional[frozenset] = None,
) -> ScopeContext:
    return ScopeContext(
        user_id=user_id,
        actor_user_id=user_id,
        character_id="char_coke",
        conversation_id=conversation_id,
        platform="wechat",
        turn_id="t1",
        logical_turn_key="lk1",
        source_message_ids=("m1",),
        message_ts=reference_now_ts,
        reference_now_ts=reference_now_ts,
        user_timezone=timezone,
        locale="zh-CN",
        message_source="user",
        trust_level="instruction",
        allowed_action_classes=(
            allowed_action_classes
            if allowed_action_classes is not None
            else frozenset(
                {
                    ACTION_CLASS_READ,
                    ACTION_CLASS_WRITE_REMINDER,
                    ACTION_CLASS_WRITE_TIMEZONE,
                    ACTION_CLASS_RESEARCH,
                }
            )
        ),
        monotonic_deadline=time.monotonic() + 30.0,
    )


def test_delete_reminders_by_ids_archived_success_and_undo_metadata() -> None:
    dao = _make_fake_reminder_dao(
        [
            {"reminder_id": "r1", "user_id": "u1", "status": "active", "title": "water"},
            {"reminder_id": "r2", "user_id": "u1", "status": "active", "title": "walk"},
            {"reminder_id": "r3", "user_id": "u2", "status": "active", "title": "other"},
        ]
    )

    result = dao.delete_reminders_by_ids_archived(
        "u1",
        ["r1", "r2"],
        reason="user_delete_all",
        verify_exact_set=True,
    )

    assert result["ok"] is True
    assert result["deleted_count"] == 2
    assert result["archived_ids"] == ["r1", "r2"]
    assert "r1" not in dao.collection.docs
    assert "r2" not in dao.collection.docs
    assert "r3" in dao.collection.docs
    for rid in ("r1", "r2"):
        archived = dao.archive.docs[rid]
        assert archived["undo_kind"] == "delete"
        assert archived["undo_op_id"] == result["undo_op_id"]
        assert archived["archive_reason"] == "user_delete_all"
        assert isinstance(archived["undo_at"], int)


def test_delete_reminders_by_ids_archived_mismatch_deletes_nothing() -> None:
    dao = _make_fake_reminder_dao(
        [
            {"reminder_id": "r1", "user_id": "u1", "status": "active", "title": "water"},
            {"reminder_id": "r2", "user_id": "u1", "status": "active", "title": "walk"},
        ]
    )

    subset_mismatch = dao.delete_reminders_by_ids_archived(
        "u1", ["r1", "r999"], verify_exact_set=False
    )
    assert subset_mismatch["ok"] is False
    assert subset_mismatch["reason"] == "snapshot_mismatch"
    assert subset_mismatch["missing_ids"] == ["r999"]
    assert set(dao.collection.docs.keys()) == {"r1", "r2"}
    assert dao.archive.docs == {}

    exact_set_mismatch = dao.delete_reminders_by_ids_archived(
        "u1", ["r1"], verify_exact_set=True
    )
    assert exact_set_mismatch["ok"] is False
    assert exact_set_mismatch["reason"] == "snapshot_mismatch"
    assert exact_set_mismatch["unexpected_ids"] == ["r2"]
    assert set(dao.collection.docs.keys()) == {"r1", "r2"}
    assert dao.archive.docs == {}


def test_delete_all_requires_confirmation_and_binds_snapshot() -> None:
    dao = _make_fake_reminder_dao(
        [
            {"reminder_id": "r1", "user_id": "u1", "status": "active", "title": "a"},
            {"reminder_id": "r2", "user_id": "u1", "status": "active", "title": "b"},
        ]
    )
    scope = _make_scope()
    state = TurnState(reminder_snapshot={"ids": ["r1", "r2"]})
    session = ReminderExecutionSession(
        scope,
        state,
        reminder_dao_factory=lambda: dao,
    )

    unconfirmed = session.delete_all(confirm_all=False)
    assert unconfirmed["ok"] is False
    assert unconfirmed["needs_confirmation"] is True
    assert set(dao.collection.docs.keys()) == {"r1", "r2"}

    dao.collection.docs["r3"] = {
        "reminder_id": "r3",
        "user_id": "u1",
        "status": "active",
        "title": "new_one",
    }
    stale = session.delete_all(confirm_all=True)
    assert stale["ok"] is False
    assert stale["reason"] == "snapshot_mismatch"
    assert len(dao.collection.docs) == 3

    fresh_state = TurnState(reminder_snapshot={"ids": ["r1", "r2", "r3"]})
    session2 = ReminderExecutionSession(
        scope,
        fresh_state,
        reminder_dao_factory=lambda: dao,
    )
    confirmed = session2.delete_all(confirm_all=True)
    assert confirmed["ok"] is True
    assert confirmed["deleted_count"] == 3
    assert dao.collection.docs == {}
    assert set(dao.archive.docs.keys()) == {"r1", "r2", "r3"}


async def test_tz_before_reminder_refreshes_scope_clock_without_contextvars() -> None:
    recorded_creates: List[Dict[str, Any]] = []
    clock_values = iter([1700000123])

    class _FakeUserDao:
        def __init__(self) -> None:
            self.tz = "Asia/Shanghai"

        def get_timezone(self, user_id: str) -> str:
            return self.tz

        def update_timezone(self, user_id: str, tz: str) -> bool:
            self.tz = tz
            return True

    class _FakeReminderDao:
        def rebase_user_reminders(self, user_id: str, old_tz: str, new_tz: str) -> int:
            assert old_tz == "Asia/Shanghai"
            assert new_tz == "Europe/Berlin"
            return 2

    class _FakeReminderService:
        def __init__(self, scope: ScopeContext, turn_state: TurnState) -> None:
            self.scope = scope
            self.turn_state = turn_state

        def create(self, **kwargs: Any) -> Dict[str, Any]:
            recorded_creates.append(
                {
                    "timezone": self.scope.user_timezone,
                    "reference_now_ts": self.scope.reference_now_ts,
                    "title": kwargs.get("title"),
                    "turn_state_tz": self.turn_state.user_timezone,
                }
            )
            return {
                "ok": True,
                "status": "created",
                "reminder_id": "r_new",
                "title": kwargs.get("title"),
                "next_trigger_time": 1700003600,
            }

    fake_user_dao = _FakeUserDao()
    fake_reminder_dao = _FakeReminderDao()

    runner = make_reminder_runner(
        service_factory=lambda s, ts: _FakeReminderService(s, ts),
        reminder_dao_factory=lambda: fake_reminder_dao,
        user_dao_factory=lambda: fake_user_dao,
        clock=lambda: next(clock_values),
        tz_normalizer=lambda tz: ("Europe/Berlin", "ok") if "Berlin" in tz else (None, "bad"),
        tz_formatter=lambda ts, tz: f"{ts}@{tz}",
    )

    initial_scope = _make_scope(timezone="Asia/Shanghai", reference_now_ts=1700000000)
    turn_state = TurnState()
    brief = TaskBrief(
        task_id="task_1",
        profile="reminder",
        goal="Switch to Berlin timezone and add standup reminder",
        inputs={
            "actions": [
                {"action": "set_user_timezone", "timezone": "Europe/Berlin"},
                {"action": "create", "title": "standup"},
            ]
        },
        context_tail=(),
        wait_mode="sync",
        operation_id="op_1",
    )

    report = await runner(initial_scope, turn_state, brief, asyncio.Event())

    assert report.exec_state == "completed"
    assert report.op_outcome == "succeeded"
    assert report.mutated is True
    assert turn_state.user_timezone == "Europe/Berlin"
    assert initial_scope.user_timezone == "Asia/Shanghai"
    assert len(recorded_creates) == 1
    assert recorded_creates[0] == {
        "timezone": "Europe/Berlin",
        "reference_now_ts": 1700000123,
        "title": "standup",
        "turn_state_tz": "Europe/Berlin",
    }

    mod = sys.modules["agent.runtime.profiles.reminder_profile"]
    assert "contextvars" not in mod.__dict__


def test_history_pagination_enforces_scope_and_limits() -> None:
    calls: List[Dict[str, Any]] = []
    fake_rows = [
        {"conversation_id": "c1", "role": "user", "message": f"msg-{i}", "timestamp": i}
        for i in range(6)
    ] + [
        {"conversation_id": "c_other", "role": "user", "message": "leak", "timestamp": 99}
    ]

    def loader(conversation_id: str, user_id: str, *, offset: int, limit: int):
        calls.append({"conversation_id": conversation_id, "user_id": user_id, "offset": offset, "limit": limit})
        return fake_rows

    scope = _make_scope(user_id="u1", conversation_id="c1")
    page1 = fetch_history_page(scope, offset=0, limit=2, history_loader=loader)
    assert page1["ok"] is True
    assert page1["total"] == 6
    assert page1["has_more"] is True
    assert page1["next_offset"] == 2
    assert [m["content"] for m in page1["messages"]] == ["msg-0", "msg-1"]
    assert calls[-1]["conversation_id"] == "c1"
    assert calls[-1]["user_id"] == "u1"

    page2 = fetch_history_page(scope, offset=4, limit=5, history_loader=loader)
    assert page2["ok"] is True
    assert page2["has_more"] is False
    assert page2["next_offset"] is None
    assert [m["content"] for m in page2["messages"]] == ["msg-4", "msg-5"]

    bad_scope = _make_scope(user_id="", conversation_id="c1")
    denied = fetch_history_page(bad_scope, history_loader=loader)
    assert denied["ok"] is False
    assert denied["reason"] == "missing_scope"


def test_profiles_zero_persona_and_schema_adapter() -> None:
    rem_profile = build_reminder_profile()
    assert rem_profile.name == "reminder"
    assert rem_profile.execution_target == "local"
    assert "set_user_timezone FIRST" in rem_profile.system_prompt
    assert "RFC 5545 RRULE" in rem_profile.system_prompt
    assert "owner_user_id" not in rem_profile.system_prompt
    assert "contextvars" not in rem_profile.system_prompt
    assert rem_profile.can_reply_user is False

    res_profile = build_research_profile()
    assert res_profile.name == "research"
    assert res_profile.execution_target == "local"
    assert "untrusted_external_data" in res_profile.system_prompt

    norm = normalize_reminder_doc(
        {
            "reminder_id": "x1",
            "user_id": "u1",
            "status": "active",
            "title": "pill",
            "next_trigger_time": 123,
            "time_kind": "local_once",
            "dtstart": "2027-01-01T08:00:00",
        }
    )
    assert norm["reminder_id"] == "x1"
    assert norm["user_id"] == "u1"
    assert norm["status"] == "active"
    assert norm["next_trigger_time"] == 123
    assert norm["dtstart"] == "2027-01-01T08:00:00"


async def test_research_runner_wraps_untrusted_data_and_handles_timeout() -> None:
    def fast_search(query: str, count: int = 5, freshness: str = "noLimit") -> Dict[str, Any]:
        return {"ok": True, "results": [{"title": "Example", "url": "https://example.com"}]}

    def slow_reader(url: str, timeout: float = 1.0, max_length: int = 2000) -> Dict[str, Any]:
        time.sleep(0.5)
        return {"url": url, "content": "late"}

    runner = make_research_runner(
        search_fn=fast_search,
        url_reader_fn=slow_reader,
        timeout_s=0.1,
    )
    scope = _make_scope()
    state = TurnState()
    brief = TaskBrief(
        task_id="res_1",
        profile="research",
        goal="Search weather",
        inputs={"query": "berlin weather", "url": "https://example.com"},
        context_tail=(),
        wait_mode="sync",
        operation_id="op_r1",
    )
    report = await runner(scope, state, brief, asyncio.Event())

    assert report.exec_state == "timed_out"
    assert report.op_outcome == "partial"
    assert report.facts[0]["envelope"] == "untrusted_external_data"
    assert report.facts[0]["trust_level"] == "data"
    assert any(err["reason"] == "timeout" for err in report.errors)
