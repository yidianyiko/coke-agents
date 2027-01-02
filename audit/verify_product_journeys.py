import argparse
import asyncio
import datetime as dt
import json
import os
import time
import uuid
from unittest.mock import patch


UTC = dt.timezone.utc
DAY = 86400
DAILY = "FREQ=DAILY"
USER = "111111111111111111111111"
CHARACTER = "222222222222222222222222"


def setup():
    parser = argparse.ArgumentParser(
        description="Test Coke user outcomes in scratch MongoDB"
    )
    parser.add_argument("--mongo-port", type=int, default=27099)
    args = parser.parse_args()
    if not 1024 <= args.mongo_port <= 65535 or args.mongo_port == 27017:
        parser.error("use a dedicated loopback MongoDB on a nondefault port")
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1",
        COKE_MONGODB_HOST="127.0.0.1",
        COKE_MONGODB_PORT=str(args.mongo_port),
        COKE_MONGODB_NAME=f"coke_local_audit_{uuid.uuid4().hex}",
        COKE_QUEUE_MODE="poll",
    )


def timestamp(day, hour=9):
    return int(dt.datetime(2027, 1, day, hour, tzinfo=UTC).timestamp())


def iso(value):
    return (
        dt.datetime.fromtimestamp(value, UTC).isoformat() if value is not None else None
    )


def create(dao, title, day=2, *, repeat=False, user=USER, conversation="private-audit"):
    from agent.tools.reminder.rrule_service import RRuleReminderService

    service = RRuleReminderService(
        user_id=user,
        character_id=CHARACTER,
        conversation_id=conversation,
        base_timestamp=timestamp(1, 0),
        session_state={"user": {"timezone": "UTC"}},
        dao=dao,
    )
    result = service.create(
        title=title,
        time_kind="recurring" if repeat else "local_once",
        dtstart=f"2027-01-{day:02d}T09:00:00",
        rrule=DAILY if repeat else None,
    )
    assert result["ok"], result
    return dao.get_reminder_by_id(result["reminder_id"])


def insert_output(dao, text):
    from bson import ObjectId

    output = {
        "_id": ObjectId(),
        "message": text,
        "status": "pending",
        "platform": "wechat",
        "from_user": CHARACTER,
        "to_user": USER,
        "chatroom_name": None,
        "message_type": "text",
        "expect_output_timestamp": 4_102_444_800,
    }
    dao.db.outputmessages.insert_one(output)
    return output


def store_receipt(dao, output, status):
    from agent.runner import reminder_settlement
    from bson import ObjectId
    from connector.ecloud import ecloud_output

    dao.db.users.replace_one(
        {"_id": ObjectId(USER)},
        {
            "_id": ObjectId(USER),
            "platforms": {"wechat": {"account": "audit-recipient"}},
        },
        upsert=True,
    )
    dao.db.users.replace_one(
        {"_id": ObjectId(CHARACTER)},
        {"_id": ObjectId(CHARACTER), "name": "audit-character"},
        upsert=True,
    )
    dao.db.outputmessages.update_one(
        {"_id": output["_id"]},
        {"$set": {"expect_output_timestamp": 0}},
    )
    settled = []
    real_settle = reminder_settlement.settle_reminders_for_outputmessage

    def observe(output_id, receipt_state):
        assert output_id == output["_id"]
        settled.append(real_settle(output_id, receipt_state, db=dao.db))

    with (
        patch.object(
            ecloud_output, "CONF", {"ecloud": {"wId": {"audit-character": "audit-wid"}}}
        ),
        patch.object(
            ecloud_output.EcloudApi,
            "send_text",
            return_value={"code": "1000" if status == "accepted" else "1001"},
        ) as send,
        patch.object(
            reminder_settlement,
            "settle_reminders_for_outputmessage",
            side_effect=observe,
        ),
    ):
        asyncio.run(ecloud_output.output_handler())
    send.assert_called_once_with(
        {"content": output["message"], "wId": "audit-wid", "wcId": "audit-recipient"}
    )
    stored = dao.db.outputmessages.find_one({"_id": output["_id"]})
    assert stored["delivery_receipt"]["state"] == status and len(settled) == 1
    return settled[0]


def await_outputs(dao, reminders, outputs):
    from agent.runner.agent_background_handler import _handle_reminder_completion
    from agent.runner.reminder_settlement import settle_or_await_reminders

    return settle_or_await_reminders(
        reminders,
        outputs,
        reminders[0]["conversation_id"],
        db=dao.db,
        complete_fn=_handle_reminder_completion,
    )


def receipt_arrives_before_link(dao):
    from agent.runner import reminder_settlement as settlement
    from agent.tools.reminder.rrule_service import RRuleReminderService

    reminder = create(dao, "Submit signed handover")
    output = insert_output(dao, reminder["title"])
    control = create(dao, "Control: submit invoice")
    control_output = insert_output(dao, control["title"])
    assert await_outputs(dao, [control], [control_output]) == "awaiting_receipt"
    assert store_receipt(dao, control_output, "failed") == 1
    assert dao.get_reminder_by_id(control["reminder_id"])["status"] == "active"

    observed = {}
    lookup = settlement._lookup_output_doc

    def interleave(db, output_id):
        snapshot = lookup(db, output_id)
        if output_id == str(output["_id"]) and "receipt_matches" not in observed:
            observed["receipt_matches"] = store_receipt(dao, output, "failed")
        return snapshot

    with patch.object(settlement, "_lookup_output_doc", side_effect=interleave):
        observed["dispatcher_result"] = await_outputs(dao, [reminder], [output])
    row = dao.get_reminder_by_id(reminder["reminder_id"])
    service = RRuleReminderService(
        user_id=USER, character_id=CHARACTER, conversation_id="private-audit", dao=dao
    )
    visible = service.filter()["reminders"]
    observed.update(
        output=dao.db.outputmessages.find_one({"_id": output["_id"]})["status"],
        reminder=row["status"],
        control_retry=True,
        scheduler_selects_next_day=any(
            doc["reminder_id"] == reminder["reminder_id"]
            for doc in dao.find_pending_reminders(
                max(timestamp(3), int(time.time()) + DAY)
            )
        ),
        visible_in_default_list=any(
            doc["reminder_id"] == reminder["reminder_id"] for doc in visible
        ),
    )
    return row["status"] == "active" and observed[
        "scheduler_selects_next_day"
    ], observed


def rejection_is_already_terminal(dao):
    reminder = create(dao, "Call the venue before it closes")
    output = insert_output(dao, reminder["title"])
    matched = store_receipt(dao, output, "failed")
    result = await_outputs(dao, [reminder], [output])
    row = dao.get_reminder_by_id(reminder["reminder_id"])
    return row["status"] == "active" and bool(row.get("next_retry_at")), {
        "receipt_matches": matched,
        "dispatcher_result": result,
        "output": "failed",
        "reminder": row["status"],
        "triggered_count": row["triggered_count"],
        "retry_at": iso(row.get("next_retry_at")),
    }


def only_one_segment_accepted(dao):
    first = create(dao, "Send supplier quote")
    second = create(dao, "Submit transfer form")
    intro = insert_output(dao, "Two things are due:")
    first_output = insert_output(dao, first["title"])
    second_output = insert_output(dao, second["title"])
    assert (
        await_outputs(dao, [first, second], [intro, first_output, second_output])
        == "awaiting_receipt"
    )
    assert store_receipt(dao, intro, "accepted") == 0
    assert store_receipt(dao, first_output, "accepted") == 0
    matches = store_receipt(dao, second_output, "failed")
    statuses = {
        doc["title"]: dao.get_reminder_by_id(doc["reminder_id"])["status"]
        for doc in (first, second)
    }
    accepted = [
        doc["message"] for doc in dao.db.outputmessages.find({"status": "accepted"})
    ]
    return statuses[second["title"]] != "completed", {
        "accepted_texts": accepted,
        "rejected_text": second["title"],
        "settled_count": matches,
        "reminders": statuses,
    }


def service_with_snapshot(dao, moment):
    from agent.services.reminder_snapshot import build_snapshot
    from agent.tools.reminder.rrule_service import RRuleReminderService

    snapshot = build_snapshot(
        dao.find_reminders_by_user(USER, status="active"), "audit-turn", "UTC"
    )
    return RRuleReminderService(
        user_id=USER,
        character_id=CHARACTER,
        conversation_id="private-audit",
        base_timestamp=moment,
        dao=dao,
        session_state={
            "user": {"timezone": "UTC"},
            "conversation": {"conversation_info": {"reminder_snapshot": snapshot}},
        },
    )


def done_after_delivery_keeps_next_occurrence(dao):
    from agent.runtime.contracts import ACTION_CLASS_WRITE_REMINDER, TurnState
    from agent.runtime.factory import _build_reminder_subagent_tools
    from agent.runtime.profiles.reminder_profile import ReminderExecutionSession
    from agent.services.reminder_snapshot import build_snapshot

    reminder = create(dao, "Send daily handover", repeat=True)
    output = insert_output(dao, reminder["title"])
    assert await_outputs(dao, [reminder], [output]) == "awaiting_receipt"
    assert store_receipt(dao, output, "accepted") == 1
    before = dao.get_reminder_by_id(reminder["reminder_id"])
    snapshot = build_snapshot(
        dao.find_reminders_by_user(USER, status="active"), "audit-turn", "UTC"
    )
    session = ReminderExecutionSession(
        reminder_scope(timestamp(2) + 600, "UTC", ACTION_CLASS_WRITE_REMINDER),
        TurnState(reminder_snapshot=snapshot),
    )
    target_id = next(iter(snapshot["entries"]))
    result = session.execute_action("complete", target_id=target_id)
    batch = session.execute_action(
        "batch", operations=[{"action": "complete", "target_id": target_id}]
    )
    after = dao.get_reminder_by_id(reminder["reminder_id"])
    tool = next(
        tool["function"]
        for tool in _build_reminder_subagent_tools()
        if tool["function"]["name"] == "reminder_action"
    )
    exposed = "complete" in tool["parameters"]["properties"]["action"]["enum"]
    batch_reason = batch["results"][0].get("reason")
    return (
        not exposed
        and result.get("reason") == batch_reason == "unsupported_action"
        and not session.turn_state.mutated
        and after == before
        and after["next_trigger_time"] == timestamp(3)
    ), {
        "complete_exposed": exposed,
        "direct_result": result.get("reason") or result.get("status"),
        "batch_result": batch_reason or batch["results"][0].get("status"),
        "next_before_done": iso(before["next_trigger_time"]),
        "next_after_done": iso(after["next_trigger_time"]),
    }


def schedule_after_long_outage(dao):
    reminder = create(dao, "Daily shift checklist", repeat=True)
    recovered_at = timestamp(16, 10)
    sent = []
    for _ in range(20):
        rows = dao.find_pending_reminders(recovered_at)
        if not rows:
            break
        due = rows[0]
        sent.append(iso(due["next_trigger_time"]))
        output = insert_output(dao, due["title"])
        assert await_outputs(dao, [due], [output]) == "awaiting_receipt"
        assert store_receipt(dao, output, "accepted") == 1
    after = dao.get_reminder_by_id(reminder["reminder_id"])
    return len(sent) <= 1 and after["next_trigger_time"] == timestamp(17), {
        "recovered_at": iso(recovered_at),
        "sends": len(sent),
        "first": sent[0],
        "last": sent[-1],
        "next": iso(after["next_trigger_time"]),
    }


def recurring_survives_one_failed_day(dao):
    reminder = create(dao, "Daily transfer check", repeat=True)
    attempts = []
    for _ in range(3):
        output = insert_output(dao, reminder["title"])
        assert await_outputs(dao, [reminder], [output]) == "awaiting_receipt"
        assert store_receipt(dao, output, "failed") == 1
        row = dao.get_reminder_by_id(reminder["reminder_id"])
        attempts.append(
            {"status": row["status"], "delivery_attempts": row["delivery_attempts"]}
        )
    following_day = dao.find_pending_reminders(
        max(timestamp(3), int(time.time()) + DAY)
    )
    return any(
        doc["reminder_id"] == reminder["reminder_id"] for doc in following_day
    ), {
        "attempts": attempts,
        "following_day_selected": len(following_day),
        "stored_next": iso(row["next_trigger_time"]),
    }


def reminder_scope(moment, timezone, action_class):
    from agent.runtime.contracts import ScopeContext

    return ScopeContext(
        user_id=USER,
        actor_user_id=USER,
        character_id=CHARACTER,
        conversation_id="private-audit",
        platform="wechat",
        turn_id="audit",
        logical_turn_key="audit",
        source_message_ids=("audit-msg",),
        message_ts=moment,
        reference_now_ts=moment,
        user_timezone=timezone,
        locale="zh-CN",
        message_source="user",
        trust_level="instruction",
        allowed_action_classes=frozenset({action_class}),
        monotonic_deadline=time.monotonic() + 30,
    )


def retry_repairs_incomplete_timezone_change(dao):
    from agent.runtime.contracts import ACTION_CLASS_WRITE_TIMEZONE, TurnState
    from agent.runtime.profiles.reminder_profile import ReminderExecutionSession
    from bson import ObjectId

    dao.db.users.insert_one({"_id": ObjectId(USER), "timezone": "UTC"})
    reminder = create(dao, "Check opening hours after moving", day=9)

    def session(current_zone):
        scope = reminder_scope(timestamp(2), current_zone, ACTION_CLASS_WRITE_TIMEZONE)
        return ReminderExecutionSession(scope, TurnState(), clock=lambda: timestamp(2))

    with patch.object(
        type(dao), "update_reminder", side_effect=OSError("audit injected write error")
    ):
        first = session("UTC").set_user_timezone("Asia/Tokyo")
    repeated = session("Asia/Tokyo").set_user_timezone("Asia/Tokyo")
    row = dao.get_reminder_by_id(reminder["reminder_id"])
    profile_zone = dao.db.users.find_one({"_id": ObjectId(USER)})["timezone"]
    return row["timezone"] == profile_zone and row["next_trigger_time"] == timestamp(
        9, 0
    ), {
        "first_ok": first["ok"],
        "first_rebased": first["rebased_reminders"],
        "retry_ok": repeated["ok"],
        "retry_rebased": repeated["rebased_reminders"],
        "profile_timezone": profile_zone,
        "reminder_timezone": row["timezone"],
        "still_fires_at": iso(row["next_trigger_time"]),
        "expected_at": iso(timestamp(9, 0)),
    }


def filtered_list_matches_request(dao):
    create(dao, "Send handover today")
    create(dao, "Renew badge on Saturday", day=9)
    create(dao, "Review daily checklist", repeat=True)
    service = service_with_snapshot(dao, timestamp(2, 8))
    options = dict(trigger_after=timestamp(2, 0), trigger_before=timestamp(2, 23))
    today = service.filter(**options)
    recurring = service.filter(reminder_type="recurring")
    today_titles = sorted(doc["title"] for doc in today["reminders"])
    recurring_titles = sorted(doc["title"] for doc in recurring["reminders"])
    expected_today = ["Review daily checklist", "Send handover today"]
    expected_recurring = ["Review daily checklist"]
    return today_titles == expected_today and recurring_titles == expected_recurring, {
        "tool_ok": today["ok"] and recurring["ok"],
        "today": today_titles,
        "recurring": recurring_titles,
        "expected_today": expected_today,
        "expected_recurring": expected_recurring,
    }


def missing_route_is_visible(dao):
    from agent.runner import agent_background_handler as background
    from bson import ObjectId

    reminder = create(dao, "File renewal", conversation=str(ObjectId()))
    with patch.object(
        background,
        "_handle_reminder_message",
        side_effect=AssertionError("unexpected route"),
    ) as send:
        asyncio.run(background._process_single_reminder(reminder, timestamp(2), dao))
    row = dao.get_reminder_by_id(reminder["reminder_id"])
    return row["status"] != "completed", {
        "reminder": row["status"],
        "triggered_count": row["triggered_count"],
        "render_attempts": send.call_count,
        "outbox_count": dao.db.outputmessages.count_documents({}),
    }


def locked_backlog_preserves_other_users(dao):
    from agent.runner import agent_background_handler as background
    from bson import ObjectId

    now = int(time.time())
    locked = str(ObjectId())
    free = str(ObjectId())
    lock = background.lock_manager.acquire_lock(
        "conversation", locked, timeout=60, max_wait=0.2
    )
    assert lock
    try:
        dao.collection.insert_many(
            [
                {
                    "reminder_id": f"old-{i}",
                    "status": "active",
                    "conversation_id": locked,
                    "next_trigger_time": now - 60,
                    "user_id": USER,
                    "character_id": CHARACTER,
                }
                for i in range(100)
            ]
        )
        dao.collection.insert_one(
            {
                "reminder_id": "fresh",
                "status": "active",
                "conversation_id": free,
                "next_trigger_time": now - 1,
                "user_id": "333333333333333333333333",
                "character_id": CHARACTER,
            }
        )
        counts = []

        async def scan():
            for _ in range(3):
                await background.handle_pending_reminders()
                rows = dao.find_pending_reminders(now)
                counts.append(
                    {
                        "selected": len(rows),
                        "fresh_selected": any(
                            r["reminder_id"] == "fresh" for r in rows
                        ),
                    }
                )

        with patch.object(
            background, "_get_reminder_context", return_value=(None, None, None)
        ) as routing:
            asyncio.run(scan())
        return any(scan["fresh_selected"] for scan in counts), {
            "stored_due": dao.collection.count_documents(
                {"next_trigger_time": {"$lte": now}}
            ),
            "scans": counts,
            "route_lookups": routing.call_count,
        }
    finally:
        background.lock_manager.release_lock_safe("conversation", locked, lock)


def old_input_behavior(dao):
    from agent.runner.message_processor import MAX_HANDLE_AGE
    from entity.message import read_all_inputmessages, read_top_inputmessages

    now = int(time.time())
    pending = {
        "from_user": USER,
        "to_user": CHARACTER,
        "platform": "wechat",
        "chatroom_name": None,
        "status": "pending",
    }
    dao.db.inputmessages.insert_one(
        dict(
            pending,
            _id="old",
            message="Cancel the 9am handover",
            input_timestamp=now - MAX_HANDLE_AGE - 60,
        )
    )
    alone = read_top_inputmessages(
        to_user=CHARACTER, status="pending", max_handle_age=MAX_HANDLE_AGE
    )
    dao.db.inputmessages.insert_one(
        dict(pending, _id="new", message="Thanks", input_timestamp=now)
    )
    after = read_top_inputmessages(
        to_user=CHARACTER, status="pending", max_handle_age=MAX_HANDLE_AGE
    )
    batch = read_all_inputmessages(
        USER, CHARACTER, "wechat", "pending", scope_chatroom=True
    )
    return bool(alone) or all(doc["_id"] != "old" for doc in batch), {
        "max_handle_age_hours": MAX_HANDLE_AGE // 3600,
        "old_alone_eligible": [doc["_id"] for doc in alone],
        "fresh_batch_trigger": [doc["_id"] for doc in after],
        "fresh_batch_contents": [doc["_id"] for doc in batch],
        "old_status": dao.db.inputmessages.find_one({"_id": "old"})["status"],
    }


def main():
    setup()
    from conf.config import CONF
    from dao.reminder_dao import ReminderDAO

    config = CONF["mongodb"]
    assert (
        config["mongodb_ip"] == "127.0.0.1"
        and config["mongodb_name"] == os.environ["COKE_MONGODB_NAME"]
    )
    dao = ReminderDAO()
    assert dao.db.name == os.environ["COKE_MONGODB_NAME"]
    dao.client.admin.command("ping")
    print(
        json.dumps(
            {"database": dao.db.name, "mongo": dao.client.address}, ensure_ascii=False
        ),
        flush=True,
    )
    checks = (
        receipt_arrives_before_link,
        rejection_is_already_terminal,
        only_one_segment_accepted,
        done_after_delivery_keeps_next_occurrence,
        schedule_after_long_outage,
        recurring_survives_one_failed_day,
        retry_repairs_incomplete_timezone_change,
        filtered_list_matches_request,
        missing_route_is_visible,
        locked_backlog_preserves_other_users,
        old_input_behavior,
    )
    failed = 0
    try:
        dao.create_indexes()
        for check in checks:
            for collection in (
                "reminders",
                "outputmessages",
                "inputmessages",
                "locks",
                "users",
            ):
                dao.db[collection].delete_many({})
            passed, evidence = check(dao)
            failed += not passed
            print(
                json.dumps(
                    {"case": check.__name__, "expectation_met": passed, **evidence},
                    ensure_ascii=False,
                ),
                flush=True,
            )
    finally:
        dao.client.drop_database(dao.db.name)
        dao.close()
    print(f"{len(checks) - failed}/{len(checks)} user-outcome expectations met")
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
