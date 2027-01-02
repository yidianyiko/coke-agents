# -*- coding: utf-8 -*-
"""
PostAnalyzeWorkflow proactive-scheduling timezone tests.

PostAnalyzeWorkflow composes CONTEXTPROMPT_时间, so the agent is shown the
USER'S wall clock and answers in that frame. Parsing the answer as
Asia/Shanghai made a Berlin user's proactive messages fire 6 hours early,
every time.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest


def _session_state(timezone=None):
    user = {"_id": "u1"}
    if timezone:
        user["timezone"] = timezone
    return {
        "user": user,
        "message_source": "user",
        "conversation": {"conversation_info": {"future": {}}},
    }


def _content(time_str="2026年08月04日20时00分"):
    return {
        "FutureResponse": {
            "FutureResponseTime": time_str,
            "FutureResponseAction": "问问他面试结果",
        }
    }


@pytest.mark.unit
class TestFutureResponseTimezone:
    def test_berlin_wall_clock_is_parsed_in_berlin(self):
        from agent.workflows.post_analyze_workflow import (
            PostAnalyzeWorkflow,
        )

        state = _session_state("Europe/Berlin")
        PostAnalyzeWorkflow()._handle_future_response(_content(), state)

        ts = state["conversation"]["conversation_info"]["future"]["timestamp"]
        local = datetime.fromtimestamp(ts, ZoneInfo("Europe/Berlin"))

        assert (local.month, local.day) == (8, 4)
        assert (local.hour, local.minute) == (20, 0)

    def test_berlin_and_shanghai_differ_by_the_offset(self):
        """The discriminating assertion: drop tz= and these two are equal."""
        from agent.workflows.post_analyze_workflow import (
            PostAnalyzeWorkflow,
        )

        workflow = PostAnalyzeWorkflow()

        berlin_state = _session_state("Europe/Berlin")
        workflow._handle_future_response(_content(), berlin_state)
        berlin_ts = berlin_state["conversation"]["conversation_info"]["future"][
            "timestamp"
        ]

        shanghai_state = _session_state("Asia/Shanghai")
        workflow._handle_future_response(_content(), shanghai_state)
        shanghai_ts = shanghai_state["conversation"]["conversation_info"]["future"][
            "timestamp"
        ]

        assert berlin_ts - shanghai_ts == 6 * 3600

    def test_user_without_timezone_is_unchanged(self):
        from agent.workflows.post_analyze_workflow import (
            PostAnalyzeWorkflow,
        )
        from util.time_util import str2timestamp

        state = _session_state()
        PostAnalyzeWorkflow()._handle_future_response(_content(), state)

        ts = state["conversation"]["conversation_info"]["future"]["timestamp"]
        assert ts == str2timestamp("2026年08月04日20时00分")
