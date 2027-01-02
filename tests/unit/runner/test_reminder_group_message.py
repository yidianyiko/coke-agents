import importlib
import sys
import types
from unittest.mock import MagicMock

import pytest


def _load_background_handler(
    monkeypatch, fake_handle_message=None, fake_context_prepare=None
):
    if fake_handle_message is None:

        async def fake_handle_message(**kwargs):
            return [], kwargs["context"], None, False

    if fake_context_prepare is None:

        def fake_context_prepare(user, character, conversation):
            return {
                "conversation": {"conversation_info": {"chat_history": []}},
                "relation": {"uid": "user-1", "cid": "character-1"},
            }

    fake_agent_handler = types.ModuleType("agent.runner.agent_handler")
    fake_agent_handler.handle_message = fake_handle_message
    fake_context = types.ModuleType("agent.runner.context")
    fake_context.context_prepare = fake_context_prepare
    monkeypatch.setitem(sys.modules, "agent.runner.agent_handler", fake_agent_handler)
    monkeypatch.setitem(sys.modules, "agent.runner.context", fake_context)

    from dao import lock

    monkeypatch.setattr(lock, "MongoDBLockManager", MagicMock())
    monkeypatch.delitem(sys.modules, "agent.runner.agent_background_handler", raising=False)
    return importlib.import_module("agent.runner.agent_background_handler")


@pytest.mark.asyncio
async def test_grouped_reminder_metadata_includes_title_for_reminder_template(
    monkeypatch,
):
    captured = {}
    now = 1778335207

    def fake_context_prepare(user, character, conversation):
        return {
            "conversation": {"conversation_info": {"chat_history": []}},
            "relation": {"uid": "user-1", "cid": "character-1"},
        }

    async def fake_handle_message(**kwargs):
        captured.update(kwargs)
        return [], kwargs["context"], None, False

    background_handler = _load_background_handler(
        monkeypatch,
        fake_handle_message=fake_handle_message,
        fake_context_prepare=fake_context_prepare,
    )

    monkeypatch.setattr(background_handler.time, "time", lambda: now)
    monkeypatch.setattr(
        background_handler,
        "_handle_reminder_completion",
        lambda reminder, conversation_id: None,
    )

    reminders = [
        {
            "reminder_id": "reminder-later",
            "title": "学习进度",
            "next_trigger_time": now + 60,
        },
        {
            "reminder_id": "reminder-now",
            "title": "晚上10点清算",
            "next_trigger_time": now,
        },
    ]

    await background_handler._handle_reminder_group_message(
        reminders=reminders,
        user={"user_id": "user-1"},
        character={"character_id": "character-1"},
        conversation={"conversation_id": "conversation-1"},
        lock="lock-1",
        conversation_id="conversation-1",
    )

    assert captured["metadata"]["title"] == "晚上10点清算；学习进度"
    assert captured["metadata"]["combined_title"] == "晚上10点清算；学习进度"


def test_due_reminder_groups_excludes_future_member_in_same_conversation(monkeypatch):
    background_handler = _load_background_handler(monkeypatch)
    now = 1778335207
    grouped = background_handler._group_reminders_by_time(
        [
            {
                "reminder_id": "due",
                "conversation_id": "conversation-1",
                "next_trigger_time": now,
            },
            {
                "reminder_id": "future",
                "conversation_id": "conversation-1",
                "next_trigger_time": now + 60,
            },
        ],
        tolerance=180,
    )

    due_groups = background_handler._due_reminder_groups(grouped, now)

    assert len(due_groups) == 1
    assert [item["reminder_id"] for item in due_groups[0][1]] == ["due"]


@pytest.mark.asyncio
async def test_process_group_never_passes_future_reminder_to_completion_path(
    monkeypatch,
):
    background_handler = _load_background_handler(monkeypatch)
    now = 1778335207
    captured = []

    async def fake_time_period_check(reminder, _now, _dao):
        return True

    async def fake_acquire_lock(_conversation_id):
        return "lock-1"

    async def fake_context(_conversation_id, _reminder):
        return (
            {"conversation_id": "conversation-1"},
            {"user_id": "user-1"},
            {"character_id": "character-1"},
        )

    async def fake_group_message(reminders, *_args):
        captured.extend(item["reminder_id"] for item in reminders)

    monkeypatch.setattr(background_handler, "_acquire_reminder_lock", fake_acquire_lock)
    monkeypatch.setattr(background_handler, "_get_reminder_context", fake_context)
    monkeypatch.setattr(
        background_handler, "_handle_reminder_group_message", fake_group_message
    )
    monkeypatch.setattr(
        background_handler.lock_manager,
        "release_lock_safe",
        lambda *_args: (True, None),
    )

    await background_handler._process_reminder_group(
        [
            {
                "reminder_id": "due",
                "conversation_id": "conversation-1",
                "next_trigger_time": now,
            },
            {
                "reminder_id": "future",
                "conversation_id": "conversation-1",
                "next_trigger_time": now + 60,
            },
        ],
        now,
        object(),
    )

    assert captured == ["due"]
