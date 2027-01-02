"""Offline checks through the Ecloud worker with a simulated API receipt."""

from unittest.mock import AsyncMock, Mock

import pytest
from pymongo.errors import DuplicateKeyError

from agent.runtime.contracts import DeliveryReceipt, RenderedSegment, ReplyDirective
from agent.runtime.inbox import SessionInbox
from agent.runtime.service import MainDecision, AgentRuntimeService
from agent.runtime.store import InMemoryRuntimeStore
from tests.integration import test_monthly_poll as monthly

at = monthly.at
dispatch = monthly.dispatch
isolated_db = monthly.isolated_db

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("scenario", ["failed", "stale", "duplicate"])
async def test_runtime_delivery(scenario):
    store = InMemoryRuntimeStore()
    inbox = SessionInbox(store)

    def wake():
        return inbox.enqueue(
            "wake_trigger",
            "conv",
            "u",
            "c",
            "wechat",
            {"reminder_id": "a"},
            event_id="due-a",
        )

    event = wake()
    decision = MainDecision(
        action="reply", reply_directive=ReplyDirective(reply_id="reply", intent="对账")
    )
    loop = AsyncMock()
    loop.run.return_value = decision

    async def render(directive, context):
        yield RenderedSegment(
            reply_id=directive.reply_id,
            segment_id="first",
            message_type="text",
            content="对账",
        )
        if scenario == "stale":
            inbox.enqueue(
                "user_message",
                "conv",
                "u",
                "c",
                "wechat",
                {"text": "暂停"},
                event_id="interrupt",
            )
            yield RenderedSegment(
                reply_id=directive.reply_id,
                segment_id="second",
                message_type="text",
                content="第二段",
            )

    receipt = "failed" if scenario == "failed" else "accepted"
    writer = AsyncMock(return_value=DeliveryReceipt(state=receipt))
    service = AgentRuntimeService(
        loop_factory=lambda **kwargs: loop,
        inbox=inbox,
        renderer=render,
        outbox_writer=writer,
    )
    result = await service.run_turn(
        events=[event],
        user={"_id": "u"},
        character={"_id": "c"},
        conversation={"_id": "conv", "platform": "wechat"},
    )
    writer.assert_awaited_once()
    assert writer.await_args.args[1].segment_id == "first"
    assert [msg["receipt_state"] for msg in result.persisted_messages] == [receipt]
    if scenario == "duplicate":
        assert result.outcome == "delivered" and result.due_reminder_delivered
        with pytest.raises(DuplicateKeyError):
            wake()
        assert inbox.claim_pending("conv") == []
    else:
        assert result.outcome == scenario
        assert not result.due_reminder_delivered
        expected = ["due-a"]
        if scenario == "stale":
            assert result.is_rollback
            expected.append("interrupt")
        else:
            assert result.error == "outbox_not_accepted"
        assert [
            doc["event_id"] for doc in store.list_pending_inbox_events("conv")
        ] == expected


async def accept_pending(d):
    assert d.db.outputmessages.count_documents({"status": "pending"}) == 1
    before = d.api.call_count
    await d.send()
    assert d.api.call_count == before + 1
    assert d.db.outputmessages.count_documents({"status": "pending"}) == 0
    assert (
        d.db.outputmessages.count_documents(
            {"status": "accepted", "delivery_receipt.state": "accepted"}
        )
        == before + 1
    )
    await d.poll()


@pytest.mark.parametrize("periodic", [False, True])
async def test_background_retry_and_settlement(dispatch, isolated_db, periodic):
    d = dispatch
    d.add()
    if periodic:
        assert isolated_db.update_reminder(
            "a", {"dtstart": "2028-02-29T20:00:00", "rrule": "FREQ=DAILY"}
        )
    d.mode = "empty"
    await d.poll()
    assert d.generated == 1
    row = d.row("a")
    assert (row["status"], row["triggered_count"], row["next_trigger_time"]) == (
        "active",
        0,
        d.now,
    )
    assert d.db.outputmessages.count_documents({}) == 0

    d.mode = "normal"
    assert row["next_retry_at"] > d.now
    d.now = row["next_retry_at"] - 1
    await d.poll()
    assert d.generated == 1
    d.now += 1
    await d.poll()
    await accept_pending(d)
    assert d.generated == 2
    row = d.row("a")
    assert row["triggered_count"] == 1
    if periodic:
        assert row["status"] == "active"
        assert row["next_trigger_time"] == at("2028-03-01")
        d.now = at("2028-03-01")
        await d.poll()
        await accept_pending(d)
        assert d.generated == 3
        assert d.row("a")["triggered_count"] == 2
        assert d.row("a")["next_trigger_time"] == at("2028-03-02")
    else:
        assert row["status"] == "completed"


async def test_background_outbox_insert_failure_retries_once(dispatch, monkeypatch):
    from agent.utils import message_util

    d = dispatch
    d.add()
    writes = []

    def reject_insert(collection, document):
        writes.append(collection)
        raise OSError("local outbox unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(message_util.MongoDBBase(), "insert_one", reject_insert)
        await d.poll()
    assert writes == ["outputmessages"]
    assert d.db.outputmessages.count_documents({}) == 0
    assert d.row("a")["status"] == "active"
    assert d.row("a")["triggered_count"] == 0

    retry_at = d.row("a")["next_retry_at"]
    assert retry_at > d.now
    d.now = retry_at
    await d.poll()
    await accept_pending(d)
    assert d.generated == 2
    assert d.row("a")["status"] == "completed"
    assert d.row("a")["triggered_count"] == 1


@pytest.mark.parametrize("api_code", ["1000", "1001"])
async def test_grouped_reminder_outbox_has_every_title_and_one_shared_receipt(
    isolated_db, monkeypatch, api_code
):
    from agent.runner import agent_background_handler as background
    from agent.runner import agent_handler, context
    from agent.runner.reminder_settlement import settle_reminders_for_outputmessage
    from agent.runtime.factory import _MainLoopAdapter
    from agent.utils import message_util
    from connector.ecloud import ecloud_output
    from dao.mongo import MongoDBBase

    dao = isolated_db
    mongo = object.__new__(MongoDBBase)
    mongo.db = dao.db
    monkeypatch.setattr(background, "mongo", mongo)
    monkeypatch.setattr(agent_handler, "_runtime_store", InMemoryRuntimeStore())
    monkeypatch.setattr(message_util, "MongoDBBase", lambda: mongo)
    monkeypatch.setattr(ecloud_output, "MongoDBBase", lambda: mongo)
    monkeypatch.setattr(ecloud_output, "CONF", {"ecloud": {"wId": {"bot": "wid"}}})
    monkeypatch.setattr(
        ecloud_output,
        "save_outputmessage",
        lambda message: mongo.replace_one(
            "outputmessages", {"_id": message["_id"]}, message
        ),
    )
    users = Mock()
    users.get_user_by_id.side_effect = [
        {"name": "bot"},
        {"platforms": {"wechat": {"account": "test-recipient"}}},
    ]
    monkeypatch.setattr(ecloud_output, "UserDAO", lambda: users)
    send = Mock(return_value={"code": api_code})
    monkeypatch.setattr(ecloud_output.EcloudApi, "send_text", send)
    monkeypatch.setattr(background.conversation_dao, "update_conversation_info", Mock())
    monkeypatch.setattr(
        _MainLoopAdapter,
        "run",
        AsyncMock(
            return_value=MainDecision(
                action="reply",
                reply_directive=ReplyDirective(reply_id="reply", intent="仅提醒对账"),
            )
        ),
    )

    conversation = {
        "_id": "grouped-test",
        "platform": "wechat",
        "chatroom_name": None,
        "conversation_info": {"chat_history": []},
    }
    user, character = {"_id": "user"}, {"_id": "character"}
    monkeypatch.setattr(
        context,
        "context_prepare",
        lambda *args: {
            "user": user,
            "character": character,
            "conversation": conversation,
            "relation": {"uid": "user", "cid": "character"},
        },
    )
    reminders = [
        {
            "reminder_id": reminder_id,
            "user_id": "user",
            "title": title,
            "conversation_id": "grouped-test",
            "next_trigger_time": due,
        }
        for reminder_id, title, due in [("form", "交表", 102), ("invoice", "对账", 101)]
    ]
    for reminder in reminders:
        dao.create_reminder(reminder)

    await background._handle_reminder_group_message(
        reminders, user, character, conversation, None, "grouped-test"
    )
    (output,) = list(dao.db.outputmessages.find())
    payload = "提醒\n1. 对账\n2. 交表"
    assert output["message"] == payload
    assert output["metadata"]["required_reminder_ids"] == ["invoice", "form"]
    for reminder in reminders:
        row = dao.get_reminder_by_id(reminder["reminder_id"])
        assert row["status"] == "dispatching"
        assert row["required_output_ids"] == [str(output["_id"])]

    await ecloud_output.output_handler()
    send.assert_called_once_with(
        {"content": payload, "wId": "wid", "wcId": "test-recipient"}
    )
    receipt_state = "accepted" if api_code == "1000" else "failed"
    stored = dao.db.outputmessages.find_one({"_id": output["_id"]})
    assert stored["delivery_receipt"]["state"] == receipt_state
    assert settle_reminders_for_outputmessage(output["_id"], receipt_state) == 0
    for reminder in reminders:
        row = dao.get_reminder_by_id(reminder["reminder_id"])
        if api_code == "1000":
            assert (row["status"], row["triggered_count"]) == ("completed", 1)
        else:
            assert (row["status"], row["triggered_count"]) == ("active", 0)
            assert row["delivery_attempts"] == 1
            assert row["next_retry_at"] > output["expect_output_timestamp"]
