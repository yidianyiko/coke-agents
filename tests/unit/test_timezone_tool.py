# -*- coding: utf-8 -*-
"""Tests for the set_user_timezone tool."""

from unittest.mock import patch

import pytest
from bson import ObjectId


def _session_state(user_id=None):
    return {
        "user": {"_id": ObjectId(user_id) if user_id else ObjectId()},
        "conversation": {"conversation_info": {"time_str": "2026年08月03日20时00分"}},
    }


@pytest.mark.unit
class TestSetUserTimezone:
    def test_valid_zone_persists_and_reports_local_time(self):
        from agent.tools.timezone_tools import (
            set_timezone_session_state,
            set_user_timezone,
        )

        set_timezone_session_state(_session_state())

        with (
            patch("agent.tools.timezone_tools.UserDAO") as mock_user_dao,
            patch("agent.tools.timezone_tools.ReminderDAO") as mock_rem_dao,
        ):
            mock_user_dao.return_value.update_timezone.return_value = True
            mock_user_dao.return_value.get_timezone.return_value = "Asia/Shanghai"
            mock_rem_dao.return_value.rebase_user_reminders.return_value = 0

            result = set_user_timezone.entrypoint("Europe/Berlin")

        assert result["ok"] is True
        assert result["timezone"] == "Europe/Berlin"
        assert "local_time" in result
        mock_user_dao.return_value.update_timezone.assert_called_once()

    def test_hallucinated_zone_rejected_before_touching_db(self):
        from agent.tools.timezone_tools import (
            set_timezone_session_state,
            set_user_timezone,
        )

        set_timezone_session_state(_session_state())

        with patch("agent.tools.timezone_tools.UserDAO") as mock_user_dao:
            result = set_user_timezone.entrypoint("Asia/Beijing")

        assert result["ok"] is False
        assert result["reason"] == "invalid"
        mock_user_dao.return_value.update_timezone.assert_not_called()

    def test_offset_form_is_normalized(self):
        from agent.tools.timezone_tools import (
            set_timezone_session_state,
            set_user_timezone,
        )

        set_timezone_session_state(_session_state())

        with (
            patch("agent.tools.timezone_tools.UserDAO") as mock_user_dao,
            patch("agent.tools.timezone_tools.ReminderDAO") as mock_rem_dao,
        ):
            mock_user_dao.return_value.update_timezone.return_value = True
            mock_user_dao.return_value.get_timezone.return_value = "Asia/Shanghai"
            mock_rem_dao.return_value.rebase_user_reminders.return_value = 0

            result = set_user_timezone.entrypoint("UTC+2")

        assert result["ok"] is True
        assert result["timezone"] == "Etc/GMT-2"

    def test_missing_user_in_session_state(self):
        from agent.tools.timezone_tools import (
            set_timezone_session_state,
            set_user_timezone,
        )

        set_timezone_session_state({})
        result = set_user_timezone.entrypoint("Europe/Berlin")

        assert result["ok"] is False
        assert result["reason"] == "no_user"

    def test_success_is_published_to_session_state(self):
        """
        The tool runs inside its own agent, so the only way the outcome can
        reach ChatResponseAgent is this session_state key -- the same channel
        reminder_tools uses for 【提醒设置工具消息】.
        """
        from agent.tools.timezone_tools import (
            set_timezone_session_state,
            set_user_timezone,
        )

        state = _session_state()
        set_timezone_session_state(state)

        with (
            patch("agent.tools.timezone_tools.UserDAO") as mock_user_dao,
            patch("agent.tools.timezone_tools.ReminderDAO") as mock_rem_dao,
        ):
            mock_user_dao.return_value.update_timezone.return_value = True
            mock_user_dao.return_value.get_timezone.return_value = "Asia/Shanghai"
            mock_rem_dao.return_value.rebase_user_reminders.return_value = 0

            set_user_timezone.entrypoint("Europe/Berlin")

        message = state["【时区设置工具消息】"]
        assert "Europe/Berlin" in message

    def test_failure_is_also_published(self):
        from agent.tools.timezone_tools import (
            set_timezone_session_state,
            set_user_timezone,
        )

        state = _session_state()
        set_timezone_session_state(state)

        with patch("agent.tools.timezone_tools.UserDAO"):
            set_user_timezone.entrypoint("Asia/Beijing")

        assert "失败" in state["【时区设置工具消息】"]

    def test_write_failure_is_reported(self):
        from agent.tools.timezone_tools import (
            set_timezone_session_state,
            set_user_timezone,
        )

        set_timezone_session_state(_session_state())

        with (
            patch("agent.tools.timezone_tools.UserDAO") as mock_user_dao,
            patch("agent.tools.timezone_tools.ReminderDAO") as mock_rem_dao,
        ):
            mock_user_dao.return_value.update_timezone.return_value = False
            result = set_user_timezone.entrypoint("Europe/Berlin")

        assert result["ok"] is False
        assert result["reason"] == "write_failed"


@pytest.mark.unit
class TestReminderRebaseWiring:
    def test_reminders_are_rebased_from_the_previous_zone(self):
        """
        The old zone must be read BEFORE update_timezone lands, otherwise the
        rebase has nothing to compute the shift from.
        """
        from agent.tools.timezone_tools import (
            set_timezone_session_state,
            set_user_timezone,
        )

        set_timezone_session_state(_session_state())
        order = []

        with (
            patch("agent.tools.timezone_tools.UserDAO") as mock_user_dao,
            patch("agent.tools.timezone_tools.ReminderDAO") as mock_rem_dao,
        ):
            mock_user_dao.return_value.get_timezone.side_effect = (
                lambda uid: order.append("read") or "Asia/Shanghai"
            )
            mock_user_dao.return_value.update_timezone.side_effect = (
                lambda uid, tz: order.append("write") or True
            )
            mock_rem_dao.return_value.rebase_user_reminders.side_effect = (
                lambda uid, old, new: order.append(f"rebase:{old}->{new}") or 3
            )

            result = set_user_timezone.entrypoint("Europe/Berlin")

        assert order == ["read", "write", "rebase:Asia/Shanghai->Europe/Berlin"]
        assert result["rebased_reminders"] == 3

    def test_rebase_failure_does_not_fail_the_timezone_change(self):
        """The timezone write already landed; a rebase error must not undo it."""
        from agent.tools.timezone_tools import (
            set_timezone_session_state,
            set_user_timezone,
        )

        set_timezone_session_state(_session_state())

        with (
            patch("agent.tools.timezone_tools.UserDAO") as mock_user_dao,
            patch("agent.tools.timezone_tools.ReminderDAO") as mock_rem_dao,
        ):
            mock_user_dao.return_value.get_timezone.return_value = "Asia/Shanghai"
            mock_user_dao.return_value.update_timezone.return_value = True
            mock_rem_dao.return_value.rebase_user_reminders.side_effect = RuntimeError(
                "mongo down"
            )

            result = set_user_timezone.entrypoint("Europe/Berlin")

        assert result["ok"] is True
        assert result["rebased_reminders"] == 0

    def test_message_mentions_the_rebase_only_when_something_moved(self):
        from agent.tools.timezone_tools import (
            set_timezone_session_state,
            set_user_timezone,
        )

        for count, should_mention in ((0, False), (2, True)):
            state = _session_state()
            set_timezone_session_state(state)
            with (
                patch("agent.tools.timezone_tools.UserDAO") as mock_user_dao,
                patch(
                    "agent.tools.timezone_tools.ReminderDAO"
                ) as mock_rem_dao,
            ):
                mock_user_dao.return_value.get_timezone.return_value = "Asia/Shanghai"
                mock_user_dao.return_value.update_timezone.return_value = True
                mock_rem_dao.return_value.rebase_user_reminders.return_value = count
                set_user_timezone.entrypoint("Europe/Berlin")

            msg = state["【时区设置工具消息】"]
            assert ("提醒" in msg) is should_mention, msg
