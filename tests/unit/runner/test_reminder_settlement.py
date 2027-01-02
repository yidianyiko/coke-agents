from uuid import uuid4

import pymongo
import pytest
from bson import ObjectId

from agent.runner.reminder_settlement import (
    settle_or_await_reminders,
    settle_reminders_for_outputmessage,
)
from dao.reminder_dao import ReminderDAO


def _make_dao(db):
    dao = object.__new__(ReminderDAO)
    dao.collection = db["reminders"]
    dao.archive = db["reminders_archive"]
    dao.db = db
    dao.close = lambda: None
    return dao


@pytest.mark.integration
def test_receipt_gated_settlement_and_backoff() -> None:
    client = pymongo.MongoClient("127.0.0.1", 27099, serverSelectionTimeoutMS=2000)
    db_name = f"coke_local_settlement_{uuid4().hex}"
    try:
        db = client[db_name]
        dao = _make_dao(db)
        settled_calls = []

        def complete(reminder, conv_id):
            settled_calls.append((reminder["reminder_id"], conv_id))
            return dao.complete_dispatch(
                reminder["reminder_id"], reminder["pending_output_ids"], None
            )

        oid1 = ObjectId()
        oid2 = ObjectId()
        db.outputmessages.insert_one({"_id": oid1, "status": "pending"})
        db.outputmessages.insert_one({"_id": oid2, "status": "pending"})
        rem = {
            "reminder_id": "rem_f2_1",
            "user_id": "u1",
            "conversation_id": "cv1",
            "title": "面试",
            "status": "active",
            "next_trigger_time": 1000,
        }
        dao.create_reminder(dict(rem))

        state = settle_or_await_reminders(
            [rem],
            [{"_id": oid1, "status": "pending"}, {"_id": oid2, "status": "pending"}],
            "cv1",
            db=db,
            complete_fn=complete,
            dao_factory=lambda: dao,
        )
        assert state == "awaiting_receipt"
        assert settled_calls == []
        doc = dao.get_reminder_by_id("rem_f2_1")
        assert doc["status"] == "dispatching"
        assert len(doc["pending_output_ids"]) == 2
        assert dao.find_pending_reminders(2000) == []

        db.outputmessages.update_one({"_id": oid1}, {"$set": {"status": "failed"}})
        assert (
            settle_reminders_for_outputmessage(
                oid1, "failed", db=db, complete_fn=complete, dao_factory=lambda: dao
            )
            == 0
        )
        assert dao.get_reminder_by_id("rem_f2_1")["status"] == "dispatching"

        db.outputmessages.update_one({"_id": oid2}, {"$set": {"status": "accepted"}})
        assert (
            settle_reminders_for_outputmessage(
                oid2, "accepted", db=db, complete_fn=complete, dao_factory=lambda: dao
            )
            == 1
        )
        assert settled_calls == []
        doc = dao.get_reminder_by_id("rem_f2_1")
        assert doc["status"] == "active"
        assert doc["delivery_attempts"] == 1
        assert doc["triggered_count"] == 0
        assert not dao.record_delivery_failure(
            "rem_f2_1", "channel_failed", pending_output_ids=[str(oid1), str(oid2)]
        )["ok"]

        accepted_output = db.outputmessages.insert_one(
            {"status": "accepted"}
        ).inserted_id
        assert (
            settle_or_await_reminders(
                [doc],
                [{"_id": accepted_output}],
                "cv1",
                db=db,
                complete_fn=complete,
                dao_factory=lambda: dao,
            )
            == "settled"
        )
        assert settled_calls == [("rem_f2_1", "cv1")]
        doc = dao.get_reminder_by_id("rem_f2_1")
        assert doc["status"] == "completed" and doc["triggered_count"] == 1
        assert not dao.complete_dispatch("rem_f2_1", [str(accepted_output)], None)

        rem_fail = {
            "reminder_id": "rem_f5_1",
            "user_id": "u1",
            "conversation_id": "cv1",
            "title": "失败测试",
            "status": "active",
            "next_trigger_time": 1000,
        }
        dao.create_reminder(dict(rem_fail))
        r1 = dao.record_delivery_failure("rem_f5_1", "empty_response", now_ts=1000)
        assert r1["status"] == "active" and r1["attempts"] == 1
        assert dao.find_pending_reminders(1010) == []
        assert len(dao.find_pending_reminders(r1["next_retry_at"])) == 1

        r2 = dao.record_delivery_failure("rem_f5_1", "content_blocked", now_ts=2000)
        assert r2["status"] == "active" and r2["attempts"] == 2
        r3 = dao.record_delivery_failure("rem_f5_1", "channel_failed", now_ts=3000)
        assert r3["status"] == "failed" and r3["attempts"] == 3
        assert dao.find_pending_reminders(999999) == []

        oid_fail = ObjectId()
        db.outputmessages.insert_one({"_id": oid_fail, "status": "failed"})
        rem_cf = {
            "reminder_id": "rem_cf_1",
            "user_id": "u1",
            "conversation_id": "cv1",
            "title": "渠道失败",
            "status": "active",
            "next_trigger_time": 1000,
        }
        dao.create_reminder(dict(rem_cf))
        dao.mark_dispatching("rem_cf_1", [str(oid_fail)], now_ts=1000)
        assert (
            settle_reminders_for_outputmessage(
                oid_fail, "failed", db=db, complete_fn=complete, dao_factory=lambda: dao
            )
            == 1
        )
        cf_doc = dao.get_reminder_by_id("rem_cf_1")
        assert cf_doc["status"] == "active"
        assert cf_doc["delivery_attempts"] == 1
        assert cf_doc["last_error"] == "channel_failed"
    finally:
        client.drop_database(db_name)
        client.close()
