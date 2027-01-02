# -*- coding: utf-8 -*-
"""Unit tests for timezone_util."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest


@pytest.mark.unit
class TestNormalizeTimezone:
    def test_valid_iana_passes_through(self):
        from util.timezone_util import normalize_timezone

        assert normalize_timezone("Europe/Berlin") == ("Europe/Berlin", "ok")
        assert normalize_timezone("Asia/Shanghai") == ("Asia/Shanghai", "ok")

    def test_whitespace_is_stripped(self):
        from util.timezone_util import normalize_timezone

        assert normalize_timezone("  Europe/Berlin  ") == ("Europe/Berlin", "ok")

    def test_hallucinated_zones_rejected(self):
        from util.timezone_util import normalize_timezone

        assert normalize_timezone("Asia/Beijing") == (None, "invalid")
        assert normalize_timezone("China/Shanghai") == (None, "invalid")
        assert normalize_timezone("America/California") == (None, "invalid")

    def test_empty_input(self):
        from util.timezone_util import normalize_timezone

        assert normalize_timezone("") == (None, "empty")
        assert normalize_timezone(None) == (None, "empty")

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("UTC+2", "Etc/GMT-2"),
            ("UTC-5", "Etc/GMT+5"),
            ("GMT+9", "Etc/GMT-9"),
            ("+8", "Etc/GMT-8"),
            ("UTC+0", "Etc/GMT"),
            ("UTC+14", "Etc/GMT-14"),
            ("UTC-12", "Etc/GMT+12"),
        ],
    )
    def test_offset_forms_map_with_inverted_sign(self, raw, expected):
        """POSIX Etc/GMT signs are inverted relative to the UTC offset."""
        from util.timezone_util import normalize_timezone

        assert normalize_timezone(raw) == (expected, "ok")

    def test_mapped_offset_has_the_offset_the_user_meant(self):
        """UTC+2 must actually report +2:00, not -2:00."""
        from util.timezone_util import normalize_timezone, resolve_tz

        name, _ = normalize_timezone("UTC+2")
        offset = datetime(2026, 8, 3, 12, tzinfo=resolve_tz(name)).utcoffset()
        assert offset == timedelta(hours=2)

    @pytest.mark.parametrize("raw", ["UTC+15", "UTC-13", "UTC-14"])
    def test_offset_out_of_range(self, raw):
        """Etc/GMT-1..-14 and Etc/GMT+1..+12 exist; the bounds are asymmetric."""
        from util.timezone_util import normalize_timezone

        assert normalize_timezone(raw) == (None, "offset_out_of_range")

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("UTC+5:30", ("Asia/Kolkata", "ok")),
            ("UTC+5:45", ("Asia/Kathmandu", "ok")),
            ("UTC+5:15", (None, "unsupported_offset_minutes")),
        ],
    )
    def test_offset_with_minutes(self, raw, expected):
        from util.timezone_util import normalize_timezone

        assert normalize_timezone(raw) == expected


@pytest.mark.unit
class TestResolveTz:
    def test_valid_name(self):
        from util.timezone_util import resolve_tz

        assert resolve_tz("Europe/Berlin") == ZoneInfo("Europe/Berlin")

    def test_falls_back_and_never_raises(self):
        from util.timezone_util import DEFAULT_TIMEZONE, resolve_tz

        for bad in [None, "", "Asia/Beijing", "garbage"]:
            assert resolve_tz(bad) == ZoneInfo(DEFAULT_TIMEZONE)

    def test_non_str_input_falls_back_and_never_raises(self):
        """resolve_tz sits on a persisted-data boundary (MongoDB round-trip),
        so a legacy/corrupted document could hand back a non-str value."""
        from util.timezone_util import DEFAULT_TIMEZONE, resolve_tz

        for bad in [123, 1.5, True, b"Asia/Shanghai", [], {}]:
            assert resolve_tz(bad) == ZoneInfo(DEFAULT_TIMEZONE)


@pytest.mark.unit
class TestShiftWallClock:
    def test_keeps_wall_clock_across_dst_spring_forward(self):
        """Berlin switches to DST on 2026-03-29; a 09:00 daily reminder
        must stay 09:00."""
        from util.timezone_util import shift_wall_clock

        tz = ZoneInfo("Europe/Berlin")
        base = int(datetime(2026, 3, 28, 9, 0, tzinfo=tz).timestamp())

        shifted = shift_wall_clock(base, tz, days=1)
        local = datetime.fromtimestamp(shifted, tz)

        assert (local.month, local.day) == (3, 29)
        assert (local.hour, local.minute) == (9, 0)
        assert shifted == base + 86400 - 3600

    def test_keeps_wall_clock_across_dst_fall_back(self):
        """Berlin switches back to standard time on 2026-10-25."""
        from util.timezone_util import shift_wall_clock

        tz = ZoneInfo("Europe/Berlin")
        base = int(datetime(2026, 10, 24, 9, 0, tzinfo=tz).timestamp())

        local = datetime.fromtimestamp(shift_wall_clock(base, tz, days=1), tz)
        assert (local.month, local.day, local.hour) == (10, 25, 9)

    def test_no_dst_zone_is_plain_arithmetic(self):
        from util.timezone_util import shift_wall_clock

        tz = ZoneInfo("Asia/Shanghai")
        base = int(datetime(2026, 3, 28, 9, 0, tzinfo=tz).timestamp())
        assert shift_wall_clock(base, tz, days=1) == base + 86400
