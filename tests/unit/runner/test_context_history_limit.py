# -*- coding: utf-8 -*-
"""Unit tests for the chat-history window fed into the chat prompt.

The window used to be a hardcoded `chat_history[-15:]` chosen to save tokens.
DeepSeek V4 raised the context limit to 1M tokens and measured spend is a few
dollars a month, so the window is now configurable and defaults higher — more
history is the whole point of a companion character.
"""

import pytest


class TestRecentChatHistory:
    """Tests for _recent_chat_history windowing"""

    @pytest.mark.unit
    def test_returns_all_messages_when_under_limit(self):
        from agent.runner.context import _recent_chat_history

        history = [{"message": f"m{i}"} for i in range(5)]

        assert _recent_chat_history(history, limit=15) == history

    @pytest.mark.unit
    def test_keeps_only_the_most_recent_when_over_limit(self):
        from agent.runner.context import _recent_chat_history

        history = [{"message": f"m{i}"} for i in range(30)]

        result = _recent_chat_history(history, limit=10)

        assert len(result) == 10
        assert result[0]["message"] == "m20"
        assert result[-1]["message"] == "m29"

    @pytest.mark.unit
    def test_handles_empty_history(self):
        from agent.runner.context import _recent_chat_history

        assert _recent_chat_history([], limit=15) == []

    @pytest.mark.unit
    def test_default_limit_is_larger_than_the_old_hardcoded_15(self):
        """Guards the intent of the change: the window was widened."""
        from agent.runner.context import CHAT_HISTORY_LIMIT

        assert CHAT_HISTORY_LIMIT > 15

    @pytest.mark.unit
    def test_uses_module_default_when_limit_omitted(self):
        from agent.runner.context import CHAT_HISTORY_LIMIT, _recent_chat_history

        history = [{"message": f"m{i}"} for i in range(CHAT_HISTORY_LIMIT + 20)]

        assert len(_recent_chat_history(history)) == CHAT_HISTORY_LIMIT
