import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pymongo
import pytest

from agent.runtime.contracts import ACTION_CLASS_READ, ACTION_CLASS_WRITE_TIMEZONE, ScopeContext, TurnState
from agent.runtime.profiles.reminder_profile import ReminderExecutionSession
from agent.tools.reminder.rrule_service import RRuleReminderService
from dao.reminder_dao import ReminderDAO


def _make_dao(db):
    dao = object.__new__(ReminderDAO)
    dao.collection = db["reminders"]
    dao.archive = db["reminders_archive"]
    dao.db = db
    dao.close = lambda: None
    return dao


@pytest.mark.asyncio
async def test_all_7_audit_bugfixes() -> None:
    client = pymongo.MongoClient("127.0.0.1", 27099, serverSelectionTimeoutMS=2000)
    db_name = "coke_local_audit7_verify"
    client.drop_database(db_name)
    try:
        db = client[db_name]
        dao = _make_dao(db)
        sh = ZoneInfo("Asia/Shanghai")

        import agent.runner.agent_background_handler as bg

        orig_now = bg.time.time
        now_dt = datetime.datetime(2027, 1, 16, 9, 5, tzinfo=sh)
        now_ts = int(now_dt.timestamp())
        bg.time.time = lambda: now_ts
        try:
            old_ts = int(datetime.datetime(2027, 1, 1, 9, 0, tzinfo=sh).timestamp())
            dao.create_reminder(
                {
                    "reminder_id": "rem_outage",
                    "user_id": "u1",
                    "conversation_id": "cv1",
                    "title": "吃药",
                    "status": "dispatching",
                    "timezone": "Asia/Shanghai",
                    "time_kind": "recurring",
                    "dtstart": "2027-01-01T09:00:00",
                    "rrule": "FREQ=DAILY",
                    "next_trigger_time": old_ts,
                    "pending_output_ids": ["out_1"],
                    "triggered_count": 0,
                }
            )
            import dao.reminder_dao as rdao_mod

            orig_cls = rdao_mod.ReminderDAO
            rdao_mod.ReminderDAO = lambda: dao
            try:
                bg._handle_reminder_completion(dao.get_reminder_by_id("rem_outage"), "cv1")
            finally:
                rdao_mod.ReminderDAO = orig_cls

            after_outage = dao.get_reminder_by_id("rem_outage")
            assert after_outage["status"] == "active"
            next_dt = datetime.datetime.fromtimestamp(after_outage["next_trigger_time"], sh)
            assert (next_dt.month, next_dt.day, next_dt.hour) == (1, 17, 9)
        finally:
            bg.time.time = orig_now

        today_ts = int(datetime.datetime(2027, 1, 16, 9, 0, tzinfo=sh).timestamp())
        dao.create_reminder(
            {
                "reminder_id": "rem_daily_fail",
                "user_id": "u1",
                "conversation_id": "cv1",
                "title": "每日打卡",
                "status": "active",
                "timezone": "Asia/Shanghai",
                "time_kind": "recurring",
                "dtstart": "2027-01-16T09:00:00",
                "rrule": "FREQ=DAILY",
                "next_trigger_time": today_ts,
            }
        )
        dao.record_delivery_failure("rem_daily_fail", "e1", now_ts=today_ts + 10)
        dao.record_delivery_failure("rem_daily_fail", "e2", now_ts=today_ts + 60)
        res3 = dao.record_delivery_failure("rem_daily_fail", "e3", now_ts=today_ts + 200)
        assert res3["status"] == "active"
        df_doc = dao.get_reminder_by_id("rem_daily_fail")
        assert df_doc["status"] == "active"
        assert df_doc["delivery_attempts"] == 0
        assert df_doc["missed_count"] == 1
        df_dt = datetime.datetime.fromtimestamp(df_doc["next_trigger_time"], sh)
        assert (df_dt.month, df_dt.day, df_dt.hour) == (1, 17, 9)

        tokyo = ZoneInfo("Asia/Tokyo")
        utc_ts = int(datetime.datetime(2027, 2, 1, 9, 0, tzinfo=ZoneInfo("UTC")).timestamp())
        dao.create_reminder(
            {
                "reminder_id": "rem_stuck_utc",
                "user_id": "u_tz",
                "conversation_id": "cv_tz",
                "title": "开会",
                "status": "active",
                "timezone": "UTC",
                "time_kind": "local_once",
                "dtstart": "2027-02-01T09:00:00",
                "rrule": None,
                "next_trigger_time": utc_ts,
            }
        )
        rebased_n = dao.rebase_user_reminders("u_tz", "Asia/Tokyo", "Asia/Tokyo")
        assert rebased_n == 1
        tk_doc = dao.get_reminder_by_id("rem_stuck_utc")
        assert tk_doc["timezone"] == "Asia/Tokyo"
        tk_dt = datetime.datetime.fromtimestamp(tk_doc["next_trigger_time"], tokyo)
        assert (tk_dt.hour, tk_dt.minute) == (9, 0)

        scope = ScopeContext(
            turn_id="t1",
            conversation_id="cv_tz",
            user_id="u_tz",
            character_id="c1",
            platform="wechat",
            actor_user_id="u_tz",
            message_source="user",
            trust_level="instruction",
            user_timezone="Asia/Tokyo",
            locale="zh-CN",
            reference_now_ts=now_ts,
            message_ts=now_ts,
            monotonic_deadline=999999999.0,
            logical_turn_key="tk",
            source_message_ids=("m1",),
            allowed_action_classes=frozenset({ACTION_CLASS_READ, ACTION_CLASS_WRITE_TIMEZONE}),
        )

        class _BoomDao:
            def rebase_user_reminders(self, *a, **k):
                raise RuntimeError("rebase_write_error")

            def close(self):
                pass

        class _FakeUserDao:
            def get_timezone(self, uid):
                return "UTC"

            def update_timezone(self, uid, tz):
                return True

            def close(self):
                pass

        sess = ReminderExecutionSession(
            scope,
            TurnState(user_timezone="UTC"),
            reminder_dao_factory=lambda: _BoomDao(),
            user_dao_factory=lambda: _FakeUserDao(),
        )
        tz_err = sess.set_user_timezone("Asia/Tokyo")
        assert tz_err["ok"] is False and tz_err["reason"] == "rebase_failed"

        svc = RRuleReminderService(
            user_id="u_flt",
            character_id="c1",
            conversation_id="cv_flt",
            base_timestamp=int(datetime.datetime(2027, 1, 10, 8, 0, tzinfo=sh).timestamp()),
            session_state={"user": {"_id": "u_flt", "timezone": "Asia/Shanghai"}, "conversation": {"conversation_info": {}}},
            dao=dao,
        )
        dao.create_reminder(
            {
                "reminder_id": "f_today_once",
                "user_id": "u_flt",
                "status": "active",
                "title": "今天开会",
                "rrule": None,
                "next_trigger_time": int(datetime.datetime(2027, 1, 10, 14, 0, tzinfo=sh).timestamp()),
            }
        )
        dao.create_reminder(
            {
                "reminder_id": "f_tmr_rec",
                "user_id": "u_flt",
                "status": "active",
                "title": "每天喝水",
                "rrule": "FREQ=DAILY",
                "next_trigger_time": int(datetime.datetime(2027, 1, 11, 9, 0, tzinfo=sh).timestamp()),
            }
        )
        only_rec = svc.filter(reminder_type="recurring")
        assert [r["title"] for r in only_rec["reminders"]] == ["每天喝水"]
        only_today = svc.filter(trigger_after="2027-01-10", trigger_before="2027-01-10")
        assert [r["title"] for r in only_today["reminders"]] == ["今天开会"]

        dao.create_reminder(
            {
                "reminder_id": "rem_no_conv",
                "user_id": "u_nc",
                "character_id": "c1",
                "conversation_id": "missing_conv",
                "title": "孤儿提醒",
                "status": "active",
                "next_trigger_time": now_ts - 10,
            }
        )
        orig_acq = bg._acquire_reminder_lock
        orig_ctx = bg._get_reminder_context
        orig_rel = bg.lock_manager.release_lock_safe
        bg._acquire_reminder_lock = AsyncMock(return_value="lk1")
        bg._get_reminder_context = AsyncMock(return_value=(None, None, None))
        bg.lock_manager.release_lock_safe = Mock(return_value=(True, ""))
        try:
            await bg._process_single_reminder(dao.get_reminder_by_id("rem_no_conv"), now_ts, dao)
        finally:
            bg._acquire_reminder_lock = orig_acq
            bg._get_reminder_context = orig_ctx
            bg.lock_manager.release_lock_safe = orig_rel
        nc_doc = dao.get_reminder_by_id("rem_no_conv")
        assert nc_doc["status"] == "active"
        assert nc_doc["last_error"] == "missing_context"
        assert nc_doc["delivery_attempts"] == 1

        for i in range(105):
            dao.create_reminder(
                {
                    "reminder_id": f"locked_{i}",
                    "user_id": "u_lk",
                    "conversation_id": "conv_locked",
                    "title": f"L{i}",
                    "status": "active",
                    "next_trigger_time": 1000 + i,
                }
            )
        dao.create_reminder(
            {
                "reminder_id": "other_user_due",
                "user_id": "u_other",
                "conversation_id": "conv_other",
                "title": "别人的提醒",
                "status": "active",
                "next_trigger_time": 5000,
            }
        )
        picked = dao.find_pending_reminders(
            6000, exclude_conversation_ids=["conv_locked"]
        )
        assert any(d["reminder_id"] == "other_user_due" for d in picked)

        import entity.message as msg_mod

        orig_find_many = msg_mod._mongo.find_many
        captured = {}

        def _spy_find_many(col, query):
            captured["col"] = col
            captured["query"] = query
            return []

        msg_mod._mongo.find_many = _spy_find_many
        try:
            msg_mod.read_all_inputmessages(
                "u1", "c1", "wechat", "pending", chatroom_name=None, scope_chatroom=True, min_timestamp=12345
            )
        finally:
            msg_mod._mongo.find_many = orig_find_many
        assert captured["query"]["input_timestamp"] == {"$gte": 12345}
    finally:
        client.drop_database(db_name)
        client.close()
