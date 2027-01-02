# -*- coding: utf-8 -*-
"""
Rebasing a user's reminders when they change timezone.

The semantics being implemented: a reminder's WALL CLOCK is what the user
meant. "每天8点起床" means 8am wherever they are, so after moving
Beijing -> Berlin it must fire at 08:00 Berlin, not at 02:00 Berlin (which
is what preserving the absolute instant would give).

This is pure arithmetic and deliberately involves no LLM. It is also
reversible: rebasing back to the original zone restores the original epoch.
"""

from datetime import datetime
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest


@pytest.mark.unit
class TestRebaseWallClock:
    def test_keeps_the_clock_reading_across_zones(self):
        from util.timezone_util import rebase_wall_clock

        sh = ZoneInfo("Asia/Shanghai")
        be = ZoneInfo("Europe/Berlin")
        original = int(datetime(2026, 8, 5, 8, 0, tzinfo=sh).timestamp())

        moved = rebase_wall_clock(original, "Asia/Shanghai", "Europe/Berlin")

        local = datetime.fromtimestamp(moved, be)
        assert (local.hour, local.minute) == (8, 0)
        assert (local.month, local.day) == (8, 5)
        assert moved - original == 6 * 3600

    def test_is_reversible(self):
        from util.timezone_util import rebase_wall_clock

        original = int(
            datetime(2026, 8, 5, 8, 0, tzinfo=ZoneInfo("Asia/Shanghai")).timestamp()
        )
        there = rebase_wall_clock(original, "Asia/Shanghai", "Europe/Berlin")
        back = rebase_wall_clock(there, "Europe/Berlin", "Asia/Shanghai")
        assert back == original

    def test_same_zone_is_a_noop(self):
        from util.timezone_util import rebase_wall_clock

        ts = 1785000000
        assert rebase_wall_clock(ts, "Asia/Shanghai", "Asia/Shanghai") == ts

    def test_target_zone_dst_is_respected(self):
        """A winter reading rebased into Berlin must land on CET, not CEST."""
        from util.timezone_util import rebase_wall_clock

        sh = ZoneInfo("Asia/Shanghai")
        be = ZoneInfo("Europe/Berlin")
        original = int(datetime(2026, 1, 15, 8, 0, tzinfo=sh).timestamp())

        local = datetime.fromtimestamp(
            rebase_wall_clock(original, "Asia/Shanghai", "Europe/Berlin"), be
        )
        assert (local.hour, local.minute) == (8, 0)
        assert local.tzname() == "CET"

    def test_unusable_zone_falls_back_without_raising(self):
        from util.timezone_util import rebase_wall_clock

        ts = 1785000000
        assert isinstance(rebase_wall_clock(ts, "Asia/Beijing", "Europe/Berlin"), int)


def _dao_with(reminders):
    from dao.reminder_dao import ReminderDAO

    dao = ReminderDAO.__new__(ReminderDAO)
    dao.collection = MagicMock()

    def _find(user_id, status=None, status_list=None):
        rows = list(reminders)
        if status:
            rows = [r for r in rows if r.get("status") == status]
        if status_list:
            rows = [r for r in rows if r.get("status") in status_list]
        return rows

    dao.find_reminders_by_user = MagicMock(side_effect=_find)
    dao.update_reminder = MagicMock(return_value=True)
    return dao


@pytest.mark.unit
class TestRebaseUserReminders:
    def test_scheduled_reminder_keeps_its_wall_clock(self):
        sh = ZoneInfo("Asia/Shanghai")
        be = ZoneInfo("Europe/Berlin")
        original = int(datetime(2026, 8, 5, 8, 0, tzinfo=sh).timestamp())

        dao = _dao_with(
            [
                {
                    "reminder_id": "r1",
                    "status": "active",
                    "timezone": "Asia/Shanghai",
                    "next_trigger_time": original,
                }
            ]
        )

        count = dao.rebase_user_reminders("u1", "Asia/Shanghai", "Europe/Berlin")

        assert count == 1
        _, update = dao.update_reminder.call_args[0]
        local = datetime.fromtimestamp(update["next_trigger_time"], be)
        assert (local.hour, local.minute) == (8, 0)
        assert update["timezone"] == "Europe/Berlin"

    def test_inbox_task_gets_the_zone_but_no_time_invented(self):
        dao = _dao_with(
            [
                {
                    "reminder_id": "r2",
                    "status": "active",
                    "timezone": "Asia/Shanghai",
                    "next_trigger_time": None,
                }
            ]
        )

        dao.rebase_user_reminders("u1", "Asia/Shanghai", "Europe/Berlin")

        _, update = dao.update_reminder.call_args[0]
        assert update["timezone"] == "Europe/Berlin"
        assert "next_trigger_time" not in update

    def test_rrule_reminder_follows_new_timezone(self):
        """
        Recurring RRULE reminders carry wall-clock dtstart, so moving zones
        updates timezone and recomputes next_trigger_time in the new zone.
        """
        dao = _dao_with(
            [
                {
                    "reminder_id": "r3",
                    "status": "active",
                    "timezone": "Asia/Shanghai",
                    "time_kind": "recurring",
                    "dtstart": "2027-01-01T09:00:00",
                    "rrule": "FREQ=DAILY",
                    "next_trigger_time": 1798765200,
                }
            ]
        )

        dao.rebase_user_reminders("u1", "Asia/Shanghai", "Europe/Berlin")

        _, update = dao.update_reminder.call_args[0]
        assert update["timezone"] == "Europe/Berlin"
        dt = datetime.fromtimestamp(update["next_trigger_time"], ZoneInfo("Europe/Berlin"))
        assert (dt.hour, dt.minute) == (9, 0)

    def test_uses_each_reminders_own_stored_zone_not_the_users(self):
        """
        A reminder created before an earlier move carries a different zone.
        Rebasing must start from ITS zone, otherwise the shift is wrong.
        """
        tokyo = ZoneInfo("Asia/Tokyo")
        be = ZoneInfo("Europe/Berlin")
        original = int(datetime(2026, 8, 5, 8, 0, tzinfo=tokyo).timestamp())

        dao = _dao_with(
            [
                {
                    "reminder_id": "r4",
                    "status": "active",
                    "timezone": "Asia/Tokyo",
                    "next_trigger_time": original,
                }
            ]
        )

        dao.rebase_user_reminders("u1", "Asia/Shanghai", "Europe/Berlin")

        _, update = dao.update_reminder.call_args[0]
        local = datetime.fromtimestamp(update["next_trigger_time"], be)
        assert (local.hour, local.minute) == (8, 0)

    def test_inactive_reminders_are_left_alone(self):
        dao = _dao_with(
            [
                {
                    "reminder_id": "r5",
                    "status": "completed",
                    "timezone": "Asia/Shanghai",
                    "next_trigger_time": 1785000000,
                }
            ]
        )

        assert dao.rebase_user_reminders("u1", "Asia/Shanghai", "Europe/Berlin") == 0
        dao.update_reminder.assert_not_called()

    def test_same_zone_touches_nothing(self):
        dao = _dao_with(
            [
                {
                    "reminder_id": "r6",
                    "status": "active",
                    "timezone": "Asia/Shanghai",
                    "next_trigger_time": 1785000000,
                }
            ]
        )

        assert dao.rebase_user_reminders("u1", "Asia/Shanghai", "Asia/Shanghai") == 0
        dao.update_reminder.assert_not_called()

    def test_one_bad_reminder_does_not_abort_the_rest(self):
        dao = _dao_with(
            [
                {
                    "reminder_id": "bad",
                    "status": "active",
                    "timezone": "Asia/Shanghai",
                    "next_trigger_time": "not-a-timestamp",
                },
                {
                    "reminder_id": "good",
                    "status": "active",
                    "timezone": "Asia/Shanghai",
                    "next_trigger_time": 1785000000,
                },
            ]
        )

        count = dao.rebase_user_reminders("u1", "Asia/Shanghai", "Europe/Berlin")

        assert count == 1
        assert dao.update_reminder.call_args[0][0] == "good"
