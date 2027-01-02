import datetime
from typing import Any, Dict, List, Optional
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from agent.tools.reminder.rrule_service import RRuleReminderService
from agent.services.reminder_snapshot import build_snapshot
from dao.reminder_dao import ReminderDAO
from util.rrule_util import (
    RRuleError,
    compute_next_occurrences,
    format_occurrences_local,
    format_rrule_label,
    legacy_recurrence_to_rrule,
    validate_rrule,
)


class _MemDao:
    def __init__(self) -> None:
        self.docs: Dict[str, Dict[str, Any]] = {}
        self.archived: Dict[str, Dict[str, Any]] = {}

    def create_reminder(self, doc: Dict[str, Any]) -> str:
        self.docs[doc["reminder_id"]] = dict(doc)
        return doc["reminder_id"]

    def get_reminder_by_id(self, rid: str) -> Optional[Dict[str, Any]]:
        doc = self.docs.get(rid)
        return dict(doc) if doc else None

    def find_reminders_by_user(
        self, user_id: str, status: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        return [
            dict(d)
            for d in self.docs.values()
            if d["user_id"] == user_id and (status is None or d["status"] == status)
        ]

    def filter_reminders(
        self,
        user_id: str,
        status_list: Optional[List[str]] = None,
        keyword: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        allowed = set(status_list or ["active"])
        return [
            dict(d)
            for d in self.docs.values()
            if d["user_id"] == user_id
            and d["status"] in allowed
            and (not keyword or keyword in d["title"])
        ]

    def update_reminder(self, rid: str, fields: Dict[str, Any]) -> bool:
        if rid not in self.docs:
            return False
        self.docs[rid].update(fields)
        return True

    def archive_reminder(self, rid: str, op_id: str, at_ts: int) -> Optional[Dict[str, Any]]:
        doc = self.docs.pop(rid, None)
        if not doc:
            return None
        doc["undo_op_id"] = op_id
        doc["undo_at"] = at_ts
        self.archived[rid] = doc
        return dict(doc)

    def close(self) -> None:
        pass


def test_rrule_month_end_hits_feb_28_and_leap_feb_29() -> None:
    occ = compute_next_occurrences(
        "2026-12-31T20:00:00",
        "Asia/Shanghai",
        "FREQ=MONTHLY;BYMONTHDAY=-1",
        after_ts=int(datetime.datetime.fromisoformat("2026-12-31T10:00:00+08:00").timestamp()),
        count=4,
    )
    assert format_occurrences_local(occ, "Asia/Shanghai") == [
        "2026-12-31 20:00 +08:00",
        "2027-01-31 20:00 +08:00",
        "2027-02-28 20:00 +08:00",
        "2027-03-31 20:00 +08:00",
    ]
    leap_occ = compute_next_occurrences(
        "2028-01-31T20:00:00",
        "Asia/Shanghai",
        "FREQ=MONTHLY;BYMONTHDAY=-1",
        after_ts=int(datetime.datetime.fromisoformat("2028-01-31T20:01:00+08:00").timestamp()),
        count=2,
    )
    assert format_occurrences_local(leap_occ, "Asia/Shanghai") == [
        "2028-02-29 20:00 +08:00",
        "2028-03-31 20:00 +08:00",
    ]


def test_rrule_last_weekday_and_monthly_31_rfc_skip() -> None:
    occ = compute_next_occurrences(
        "2027-01-01T20:00:00",
        "Asia/Shanghai",
        "FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1",
        count=3,
    )
    assert format_occurrences_local(occ, "Asia/Shanghai") == [
        "2027-01-29 20:00 +08:00",
        "2027-02-26 20:00 +08:00",
        "2027-03-31 20:00 +08:00",
    ]
    skip_occ = compute_next_occurrences(
        "2027-01-31T20:00:00",
        "Asia/Shanghai",
        "FREQ=MONTHLY;BYMONTHDAY=31",
        count=3,
    )
    assert format_occurrences_local(skip_occ, "Asia/Shanghai") == [
        "2027-01-31 20:00 +08:00",
        "2027-03-31 20:00 +08:00",
        "2027-05-31 20:00 +08:00",
    ]


def test_validate_rrule_rejects_missing_month_day_and_high_frequency() -> None:
    with pytest.raises(RRuleError) as exc1:
        validate_rrule("FREQ=MONTHLY")
    assert exc1.value.code == "missing_month_day"

    with pytest.raises(RRuleError) as exc2:
        validate_rrule("FREQ=MINUTELY;INTERVAL=10")
    assert exc2.value.code == "frequency_too_high"

    norm, _ = validate_rrule("RRULE:freq=daily;byhour=9,10,11;byminute=0,30")
    assert norm == "FREQ=DAILY;BYHOUR=9,10,11;BYMINUTE=0,30"


def test_rrule_service_create_update_delete_and_rebase() -> None:
    dao = _MemDao()
    base_ts = int(datetime.datetime.fromisoformat("2026-12-31T10:00:00+08:00").timestamp())
    state: Dict[str, Any] = {
        "user": {"timezone": "Asia/Shanghai"},
        "conversation": {"conversation_info": {}},
    }
    svc = RRuleReminderService(
        user_id="u1",
        character_id="c1",
        conversation_id="cv1",
        base_timestamp=base_ts,
        session_state=state,
        dao=dao,
    )

    defaulted = svc.create(
        title="对账",
        time_kind="recurring",
        dtstart="2026-12-31T20:00:00",
        rrule="FREQ=MONTHLY",
    )
    assert defaulted["ok"] is True
    assert defaulted["rrule"] == "FREQ=MONTHLY;BYMONTHDAY=31"
    assert defaulted["assumed_from"] == "monthly_day=31"
    dao.docs.pop(defaulted["reminder_id"], None)

    inbox_task = svc.create(title="买牛奶", time_kind="inbox")
    assert inbox_task["ok"] is True
    assert inbox_task["untimed"] is True
    assert inbox_task["will_trigger"] is False
    dao.docs.pop(inbox_task["reminder_id"], None)

    too_short = svc.create(
        title="喝水",
        time_kind="relative",
        relative={"amount": 1.5, "unit": "minute"},
    )
    assert too_short["ok"] is False and too_short["reason"] == "duration_too_short"
    assert too_short["min_minutes"] == 3

    bad_sec = svc.create(
        title="喝水",
        time_kind="relative",
        relative={"amount": 10, "unit": "second"},
    )
    assert bad_sec["ok"] is False and bad_sec["reason"] == "invalid_relative"

    too_soon_once = svc.create(
        title="喝水",
        time_kind="local_once",
        dtstart="2026-12-31T10:02:00",
    )
    assert too_soon_once["ok"] is False and too_soon_once["reason"] == "duration_too_short"
    assert too_soon_once["min_minutes"] == 3
    assert too_soon_once["received_dtstart"] == "2026-12-31T10:02:00"
    assert "current_local_time" in too_soon_once

    in_past = svc.create(
        title="网球",
        time_kind="local_once",
        dtstart="2026-01-05T12:00:00",
    )
    assert in_past["ok"] is False and in_past["reason"] == "time_in_past"
    assert in_past["received_dtstart"] == "2026-01-05T12:00:00"
    assert "2026-12-31" in in_past["current_local_time"]

    created = svc.create(
        title="对账",
        time_kind="recurring",
        dtstart="2026-12-31T20:00:00",
        rrule="FREQ=MONTHLY;BYMONTHDAY=-1",
    )
    assert created["ok"] is True
    assert created["rule_label"] == "每月最后一天"
    assert created["next_occurrences"] == [
        "2026-12-31 20:00 +08:00",
        "2027-01-31 20:00 +08:00",
        "2027-02-28 20:00 +08:00",
    ]
    assert "recurrence" not in dao.docs[created["reminder_id"]]
    assert "time_period" not in dao.docs[created["reminder_id"]]

    rel = svc.create(
        title="喝水",
        time_kind="relative",
        relative={"amount": 20, "unit": "minute"},
    )
    assert rel["ok"] is True and rel["time_kind"] == "relative"
    rel_ts = rel["next_trigger_time"]

    rdao = object.__new__(ReminderDAO)
    rdao.find_reminders_by_user = dao.find_reminders_by_user
    rdao.update_reminder = dao.update_reminder
    count = rdao.rebase_user_reminders("u1", "Asia/Shanghai", "Europe/Berlin")
    assert count == 2
    assert dao.docs[rel["reminder_id"]]["next_trigger_time"] == rel_ts
    berlin_dt = datetime.datetime.fromtimestamp(
        dao.docs[created["reminder_id"]]["next_trigger_time"], ZoneInfo("Europe/Berlin")
    )
    assert (berlin_dt.hour, berlin_dt.minute) == (20, 0)

    snap = build_snapshot(list(dao.docs.values()), "t1", "Europe/Berlin")
    state["conversation"]["conversation_info"]["reminder_snapshot"] = snap
    short_id = created["reminder_id"][:8]
    upd = svc.update_by_id(target_id=short_id, dtstart="2026-12-31T21:00:00")
    assert upd["ok"] is True and upd["next_occurrences"][0].startswith("2026-12-31 21:00")

    deleted = svc.delete_by_id(target_id=short_id)
    assert deleted["ok"] is True and created["reminder_id"] in dao.archived


def test_legacy_migration_helper() -> None:
    doc = {
        "recurrence": {"enabled": True, "type": "monthly", "interval": 1, "month_day": "last"},
        "next_trigger_time": 1798718400,
        "timezone": "Asia/Shanghai",
    }
    assert legacy_recurrence_to_rrule(doc) == "FREQ=MONTHLY;BYMONTHDAY=-1"
    assert format_rrule_label("FREQ=MONTHLY;BYMONTHDAY=-1") == "每月最后一天"


@pytest.mark.integration
def test_restore_latest_undo_including_legacy_completion_and_expiry() -> None:
    import pymongo
    from agent.tools.reminder.rrule_service import RRuleReminderService
    from dao.reminder_dao import ReminderDAO

    client = pymongo.MongoClient("127.0.0.1", 27099, serverSelectionTimeoutMS=2000)
    db_name = f"coke_local_undo_{uuid4().hex}"
    try:
        db = client[db_name]
        dao = object.__new__(ReminderDAO)
        dao.collection = db["reminders"]
        dao.archive = db["reminders_archive"]
        dao.db = db
        dao.close = lambda: None

        state = {
            "user": {"_id": "u_undo", "timezone": "Asia/Shanghai"},
            "conversation": {"conversation_info": {}},
        }
        svc = RRuleReminderService(
            user_id="u_undo",
            character_id="c1",
            conversation_id="cv1",
            base_timestamp=1798682400,
            session_state=state,
            dao=dao,
        )
        created = svc.create(
            title="开会",
            time_kind="local_once",
            dtstart="2027-01-01T10:00:00",
        )
        assert created["ok"] is True
        rid = created["reminder_id"]
        state["conversation"]["conversation_info"]["reminder_snapshot"] = {
            "entries": {rid[:8]: rid},
            "turn_key": "t1",
        }
        assert svc.delete_by_id(target_id=rid[:8])["ok"] is True
        assert db.reminders.count_documents({"status": "active"}) == 0

        undone = svc.undo_last()
        assert undone["ok"] is True and undone["status"] == "undone"
        assert undone["reminder"]["title"] == "开会"
        assert len(undone["restored_reminders"]) == 1
        assert undone["restored_reminders"][0]["title"] == "开会"
        assert db.reminders.count_documents({"status": "active"}) == 1

        assert dao.update_reminder(
            rid,
            {
                "status": "completed",
                "prior_status": "active",
                "undo_kind": "complete",
                "undo_op_id": "legacy-completion",
                "undo_at": svc.base_timestamp,
            },
        )
        assert db.reminders.count_documents({"status": "active"}) == 0
        undone_comp = svc.undo_last()
        assert undone_comp["ok"] is True and undone_comp["reminder"]["status"] == "active"

        assert svc.delete_by_id(target_id=rid[:8])["ok"] is True
        expired_svc = RRuleReminderService(
            user_id="u_undo",
            character_id="c1",
            conversation_id="cv1",
            base_timestamp=1798682400 + 601,
            session_state=state,
            dao=dao,
        )
        expired = expired_svc.undo_last()
        assert expired["ok"] is False and expired["reason"] == "nothing_to_undo"

        ny_svc = RRuleReminderService(
            user_id="u_undo",
            character_id="c1",
            conversation_id="cv1",
            base_timestamp=1804986000,
            session_state={"user": {"_id": "u_undo", "timezone": "America/New_York"}, "conversation": {"conversation_info": {}}},
            dao=dao,
        )
        dst_res = ny_svc.create(
            title="航班",
            time_kind="local_once",
            dtstart="2027-03-14T02:30:00",
        )
        assert dst_res["ok"] is True
        assert dst_res["dst_adjusted"] is True
        assert "03:30" in dst_res["effective_local_time"]
    finally:
        client.drop_database(db_name)
        client.close()
