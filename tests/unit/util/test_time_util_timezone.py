# -*- coding: utf-8 -*-
"""Timezone-aware tests for time_util."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest


@pytest.mark.unit
class TestRenderingHonoursTimezone:
    def test_same_epoch_renders_differently_per_zone(self):
        from util.time_util import timestamp2str

        ts = int(datetime(2026, 8, 3, 12, 0, tzinfo=ZoneInfo("UTC")).timestamp())

        assert timestamp2str(ts, tz="Asia/Shanghai") == "2026年08月03日20时00分"
        assert timestamp2str(ts, tz="Europe/Berlin") == "2026年08月03日14时00分"

    def test_weekday_follows_zone_across_date_boundary(self):
        from util.time_util import timestamp2str

        ts = int(datetime(2026, 8, 3, 20, 0, tzinfo=ZoneInfo("UTC")).timestamp())

        assert "星期二" in timestamp2str(ts, week=True, tz="Asia/Shanghai")
        assert "星期一" in timestamp2str(ts, week=True, tz="Europe/Berlin")

    def test_date2str_honours_zone(self):
        from util.time_util import date2str

        ts = int(datetime(2026, 8, 3, 20, 0, tzinfo=ZoneInfo("UTC")).timestamp())
        assert date2str(ts, tz="Asia/Shanghai") == "2026年08月04日"
        assert date2str(ts, tz="Europe/Berlin") == "2026年08月03日"

    def test_format_friendly_honours_zone(self):
        from util.time_util import format_time_friendly

        ts = int(datetime(2026, 8, 3, 1, 0, tzinfo=ZoneInfo("UTC")).timestamp())
        assert "上午9点" in format_time_friendly(ts, tz="Asia/Shanghai")
        assert "上午3点" in format_time_friendly(ts, tz="Europe/Berlin")


@pytest.mark.unit
class TestParsingHonoursTimezone:
    def test_same_wall_clock_maps_to_different_epochs(self):
        from util.time_util import str2timestamp

        sh = str2timestamp("2026年08月03日09时00分", tz="Asia/Shanghai")
        berlin = str2timestamp("2026年08月03日09时00分", tz="Europe/Berlin")

        assert sh is not None and berlin is not None
        assert berlin - sh == 6 * 3600

    def test_relative_tomorrow_lands_on_9am_local(self):
        from util.time_util import parse_relative_time

        tz = ZoneInfo("Europe/Berlin")
        base = int(datetime(2026, 8, 3, 23, 0, tzinfo=tz).timestamp())

        result = parse_relative_time("明天", base_timestamp=base, tz="Europe/Berlin")
        local = datetime.fromtimestamp(result, tz)

        assert (local.month, local.day) == (8, 4)
        assert (local.hour, local.minute) == (9, 0)

    def test_relative_minutes_is_absolute_duration(self):
        from util.time_util import parse_relative_time

        base = 1785000000
        assert (
            parse_relative_time("30分钟后", base_timestamp=base, tz="Europe/Berlin")
            == base + 1800
        )


@pytest.mark.unit
class TestBackwardCompatibility:
    def test_omitting_tz_uses_default_shanghai(self):
        from util.time_util import timestamp2str

        ts = int(datetime(2026, 8, 3, 12, 0, tzinfo=ZoneInfo("UTC")).timestamp())
        assert timestamp2str(ts) == timestamp2str(ts, tz="Asia/Shanghai")

    def test_invalid_tz_falls_back_not_raises(self):
        from util.time_util import timestamp2str

        ts = int(datetime(2026, 8, 3, 12, 0, tzinfo=ZoneInfo("UTC")).timestamp())
        assert timestamp2str(ts, tz="Asia/Beijing") == timestamp2str(
            ts, tz="Asia/Shanghai"
        )
