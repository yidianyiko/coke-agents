# -*- coding: utf-8 -*-
from connector.terminal.terminal_test_client import (
    _input_turn_finished,
    _new_output_ids,
)


def test_new_output_ids_ignores_preexisting_messages_in_timestamp_window():
    messages = [{"_id": "old"}, {"_id": "new-1"}, {"_id": "new-2"}]

    assert _new_output_ids(messages, {"old"}) == {"new-1", "new-2"}


def test_input_turn_only_finishes_on_terminal_runner_status():
    assert _input_turn_finished({"status": "handled"}) is True
    assert _input_turn_finished({"status": "failed"}) is True
    assert _input_turn_finished({"status": "pending"}) is False
    assert _input_turn_finished(None) is False
