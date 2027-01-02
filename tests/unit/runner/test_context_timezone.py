# -*- coding: utf-8 -*-
"""context 时间注入的时区测试"""

from unittest.mock import MagicMock, patch

import pytest


@pytest.mark.unit
class TestContextTimeStr:
    def test_time_str_uses_user_timezone(self):
        from util.time_util import timestamp2str

        ts = 1785000000
        assert timestamp2str(ts, week=True, tz="Europe/Berlin") != timestamp2str(
            ts, week=True, tz="Asia/Shanghai"
        )

    def test_resolver_reads_the_user_document(self):
        import agent.runner.context as context_module

        assert (
            context_module._resolve_user_timezone({"timezone": "Europe/Berlin"})
            == "Europe/Berlin"
        )

    def test_context_prepare_renders_time_str_in_user_zone(self):
        """
        The real wiring check: context_prepare must hand the user's zone to
        timestamp2str, not render with the default.

        context_prepare reaches MongoDBBase for the `relations` and
        `dailynews` lookups before it ever sets time_str, so MongoDBBase is
        stubbed here to keep this a unit test (no real Mongo connection).
        A pre-existing `relations` doc is returned so the new-user branch
        (which needs `conversation["platform"]`, absent from this minimal
        fixture) is never taken.
        """
        import agent.runner.context as context_module

        fake_mongo = MagicMock()

        def fake_find_one(collection, query):
            if collection == "relations":
                return {"_id": "r1", "relationship": {}}
            return None

        fake_mongo.find_one.side_effect = fake_find_one

        with (
            patch.object(context_module, "MongoDBBase", return_value=fake_mongo),
            patch.object(context_module, "timestamp2str") as mock_fmt,
        ):
            mock_fmt.return_value = "rendered"
            context_module.context_prepare(
                user={"_id": "u1", "timezone": "Europe/Berlin"},
                character={"_id": "c1"},
                conversation={"conversation_info": {"chat_history": []}},
            )

        assert mock_fmt.called, "context_prepare never rendered time_str"
        assert mock_fmt.call_args.kwargs.get("tz") == "Europe/Berlin"

    def test_missing_timezone_falls_back(self):
        import agent.runner.context as context_module
        from util.timezone_util import DEFAULT_TIMEZONE

        assert context_module._resolve_user_timezone({}) == DEFAULT_TIMEZONE
        assert context_module._resolve_user_timezone(None) == DEFAULT_TIMEZONE
