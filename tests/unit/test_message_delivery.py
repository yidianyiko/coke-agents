import importlib
import sys
import types
from unittest.mock import MagicMock

import pytest


def _load_ecloud_output(monkeypatch, saved, api_code):
    fake_msg = {
        "_id": "out-1",
        "platform": "wechat",
        "status": "pending",
        "from_user": "char-1",
        "to_user": "user-1",
        "message_type": "text",
        "message": "hi",
        "chatroom_name": None,
        "metadata": {},
    }

    fake_mongo_inst = MagicMock()
    fake_mongo_inst.find_one.return_value = fake_msg
    fake_user_dao = MagicMock()
    fake_user_dao.get_user_by_id.side_effect = [
        {"_id": "char-1", "name": "coke"},
        {
            "_id": "user-1",
            "platforms": {"wechat": {"id": "wx_u1", "account": "wx_u1"}},
        },
    ]

    monkeypatch.delitem(sys.modules, "connector.ecloud.ecloud_output", raising=False)
    mod = importlib.import_module("connector.ecloud.ecloud_output")
    monkeypatch.setattr(mod, "MongoDBBase", lambda: fake_mongo_inst)
    monkeypatch.setattr(mod, "UserDAO", lambda: fake_user_dao)
    monkeypatch.setattr(mod, "CONF", {"ecloud": {"wId": {"coke": "wid-1"}}})
    monkeypatch.setattr(mod, "std_to_ecloud_message", lambda m: {"content": m["message"]})
    monkeypatch.setattr(mod.EcloudApi, "send_text", staticmethod(lambda payload: {"code": api_code}))
    monkeypatch.setattr(mod, "save_outputmessage", lambda m: saved.append(dict(m)))
    return mod


async def test_ecloud_output_marks_code_1000_as_accepted(monkeypatch):
    saved = []
    mod = _load_ecloud_output(monkeypatch, saved, api_code="1000")

    await mod.output_handler()

    assert len(saved) == 1
    assert saved[0]["status"] == "accepted"
    assert saved[0]["delivery_receipt"]["state"] == "accepted"
    assert saved[0]["delivery_receipt"]["api_code"] == "1000"


async def test_ecloud_output_marks_non_1000_as_failed(monkeypatch):
    saved = []
    mod = _load_ecloud_output(monkeypatch, saved, api_code="1001")

    await mod.output_handler()

    assert len(saved) == 1
    assert saved[0]["status"] == "failed"
    assert saved[0]["delivery_receipt"]["state"] == "failed"
    assert saved[0]["delivery_receipt"]["api_code"] == "1001"


def test_read_all_inputmessages_scopes_chatroom_when_requested(monkeypatch):
    import entity.message as msg_mod

    captured = {}

    def fake_find_many(collection, query):
        captured["collection"] = collection
        captured["query"] = query
        return []

    monkeypatch.setattr(msg_mod._mongo, "find_many", fake_find_many)

    msg_mod.read_all_inputmessages(
        "u1", "c1", "wechat", "pending", chatroom_name=None, scope_chatroom=True
    )
    assert captured["query"] == {
        "platform": "wechat",
        "from_user": "u1",
        "to_user": "c1",
        "status": "pending",
        "chatroom_name": None,
    }

    msg_mod.read_all_inputmessages(
        "u1", "c1", "wechat", "pending", chatroom_name="room@chatroom", scope_chatroom=True
    )
    assert captured["query"]["chatroom_name"] == "room@chatroom"


def _load_background_handler(monkeypatch, resp_messages):
    async def fake_handle_message(**kwargs):
        return resp_messages, kwargs["context"], None, False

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
    monkeypatch.delitem(
        sys.modules, "agent.runner.agent_background_handler", raising=False
    )
    return importlib.import_module("agent.runner.agent_background_handler")


@pytest.mark.asyncio
async def test_single_reminder_empty_reply_does_not_complete(monkeypatch):
    completed = []
    bg = _load_background_handler(monkeypatch, resp_messages=[])
    monkeypatch.setattr(
        bg,
        "_handle_reminder_completion",
        lambda reminder, cid: completed.append(reminder["reminder_id"]),
    )

    await bg._handle_reminder_message(
        reminder={"reminder_id": "r1", "title": "Drink water", "next_trigger_time": 100},
        user={"user_id": "user-1"},
        character={"character_id": "character-1"},
        conversation={"conversation_id": "conv-1"},
        lock="lock-1",
        conversation_id="conv-1",
    )

    assert completed == []


@pytest.mark.asyncio
async def test_grouped_reminder_empty_reply_does_not_complete(monkeypatch):
    completed = []
    bg = _load_background_handler(monkeypatch, resp_messages=[])
    monkeypatch.setattr(
        bg,
        "_handle_reminder_completion",
        lambda reminder, cid: completed.append(reminder["reminder_id"]),
    )

    await bg._handle_reminder_group_message(
        reminders=[
            {"reminder_id": "r1", "title": "Water", "next_trigger_time": 100},
            {"reminder_id": "r2", "title": "Walk", "next_trigger_time": 100},
        ],
        user={"user_id": "user-1"},
        character={"character_id": "character-1"},
        conversation={"conversation_id": "conv-1"},
        lock="lock-1",
        conversation_id="conv-1",
    )

    assert completed == []


@pytest.mark.asyncio
async def test_grouped_reminder_reply_without_outbox_record_retries_all(monkeypatch):
    completed = []
    bg = _load_background_handler(
        monkeypatch, resp_messages=[{"message": "Time for water and walk"}]
    )
    monkeypatch.setattr(
        bg,
        "_handle_reminder_completion",
        lambda reminder, cid: completed.append(reminder["reminder_id"]),
    )
    monkeypatch.setattr(bg.conversation_dao, "update_conversation_info", lambda *a: None)
    monkeypatch.setattr(bg.mongo, "replace_one", lambda *a, **k: None)
    failed = []
    from dao import reminder_dao

    dao = MagicMock()
    dao.record_delivery_failure.side_effect = lambda *args: failed.append(args)
    monkeypatch.setattr(reminder_dao, "ReminderDAO", lambda: dao)

    await bg._handle_reminder_group_message(
        reminders=[
            {"reminder_id": "r1", "title": "Water", "next_trigger_time": 100},
            {"reminder_id": "r2", "title": "Walk", "next_trigger_time": 100},
        ],
        user={"user_id": "user-1"},
        character={"character_id": "character-1"},
        conversation={"conversation_id": "conv-1"},
        lock="lock-1",
        conversation_id="conv-1",
    )

    assert completed == []
    assert failed == [("r1", "outbox_missing"), ("r2", "outbox_missing")]
