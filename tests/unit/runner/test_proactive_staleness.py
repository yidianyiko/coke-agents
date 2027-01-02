"""
主动消息陈旧保护 (#1) 的纯函数单元测试.

覆盖 seconds_since_last_user_message：用于判断用户是否已长时间沉默，
以决定是否丢弃已规划的（可能过时的）主动话题.
"""

import pytest

from agent.runner.context import seconds_since_last_user_message

USER_ID = "user_internal_id"
CHAR_ID = "char_internal_id"


def _user_msg(ts):
    return {"from_user": USER_ID, "input_timestamp": ts, "message": "hi"}


def _char_msg(ts):
    return {"from_user": CHAR_ID, "expect_output_timestamp": ts, "message": "yo"}


@pytest.mark.unit
def test_empty_history_returns_none():
    assert seconds_since_last_user_message([], USER_ID, now=1000) is None


@pytest.mark.unit
def test_no_user_messages_returns_none():
    history = [_char_msg(100), _char_msg(200)]
    assert seconds_since_last_user_message(history, USER_ID, now=1000) is None


@pytest.mark.unit
def test_elapsed_since_last_user_message():
    history = [_user_msg(100), _char_msg(500)]
    assert seconds_since_last_user_message(history, USER_ID, now=1000) == 900


@pytest.mark.unit
def test_uses_latest_user_message_not_earlier():
    history = [_user_msg(100), _char_msg(200), _user_msg(800)]
    assert seconds_since_last_user_message(history, USER_ID, now=1000) == 200


@pytest.mark.unit
def test_ignores_trailing_character_messages():
    history = [_user_msg(800), _char_msg(900), _char_msg(950)]
    assert seconds_since_last_user_message(history, USER_ID, now=1000) == 200


@pytest.mark.unit
def test_skips_none_entries():
    history = [None, _user_msg(400), None]
    assert seconds_since_last_user_message(history, USER_ID, now=1000) == 600


@pytest.mark.unit
def test_falls_back_to_handled_timestamp():
    history = [{"from_user": USER_ID, "handled_timestamp": 300, "message": "x"}]
    assert seconds_since_last_user_message(history, USER_ID, now=1000) == 700


@pytest.mark.unit
def test_threshold_decision_stale_vs_fresh():
    threshold = 12 * 3600
    fresh = [_user_msg(1_000_000 - 3600)]
    stale = [_user_msg(1_000_000 - 13 * 3600)]
    assert seconds_since_last_user_message(fresh, USER_ID, now=1_000_000) <= threshold
    assert seconds_since_last_user_message(stale, USER_ID, now=1_000_000) > threshold
