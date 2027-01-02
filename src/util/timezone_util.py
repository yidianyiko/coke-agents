# -*- coding: utf-8 -*-
"""
Timezone parsing, validation, and DST-safe wall-clock arithmetic.

Design notes:
- The natural-language -> IANA name step is the LLM's job (the user may speak
  any language); this module only validates.
- Results are IANA names. Whole-hour offsets map to fixed Etc/GMT zones,
  and supported minute offsets map to the regions listed below.
"""

import logging
import re
from datetime import datetime, timedelta
from typing import Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)

DEFAULT_TIMEZONE = "Asia/Shanghai"

_OFFSET_RE = re.compile(r"^(?:UTC|GMT)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?$", re.I)

_MAX_EAST_HOURS = 14
_MAX_WEST_HOURS = 12

_MINUTE_OFFSET_ZONES = {
    ("+", 3, 30): "Asia/Tehran",
    ("+", 4, 30): "Asia/Kabul",
    ("+", 5, 30): "Asia/Kolkata",
    ("+", 5, 45): "Asia/Kathmandu",
    ("+", 6, 30): "Asia/Yangon",
    ("+", 8, 45): "Australia/Eucla",
    ("+", 9, 30): "Australia/Adelaide",
    ("+", 10, 30): "Australia/Lord_Howe",
    ("+", 12, 45): "Pacific/Chatham",
    ("-", 3, 30): "America/St_Johns",
}


def _is_real_zone(name: str) -> bool:
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def normalize_timezone(raw: Optional[str]) -> Tuple[Optional[str], str]:
    """
    Normalize a model-provided timezone value into an IANA name.

    Returns:
        (iana_name, reason). iana_name is None when the value can't be used.
        reason in {"ok", "empty", "invalid", "offset_out_of_range",
                   "unsupported_offset_minutes"}
    """
    if not raw or not isinstance(raw, str):
        return None, "empty"

    name = raw.strip()
    if not name:
        return None, "empty"

    if _is_real_zone(name):
        return name, "ok"

    match = _OFFSET_RE.match(name)
    if not match:
        return None, "invalid"

    sign, hours, minutes = match.group(1), int(match.group(2)), int(match.group(3) or 0)

    if minutes != 0:
        mapped = _MINUTE_OFFSET_ZONES.get((sign, hours, minutes))
        if mapped and _is_real_zone(mapped):
            return mapped, "ok"
        return None, "unsupported_offset_minutes"

    limit = _MAX_EAST_HOURS if sign == "+" else _MAX_WEST_HOURS
    if hours > limit:
        return None, "offset_out_of_range"

    if hours == 0:
        return "Etc/GMT", "ok"

    posix_sign = "-" if sign == "+" else "+"
    candidate = f"Etc/GMT{posix_sign}{hours}"
    if _is_real_zone(candidate):
        return candidate, "ok"
    return None, "invalid"


def resolve_tz(name: Optional[str]) -> ZoneInfo:
    """
    Name -> ZoneInfo. Any invalid input falls back to DEFAULT_TIMEZONE,
    never raises.

    `name` is typed as Optional[str], but this sits on a persisted-data
    boundary (values round-trip through MongoDB), so a legacy or corrupted
    document could hand back a non-str (int, float, bool, bytes, ...). The
    isinstance guard mirrors normalize_timezone's, and TypeError is kept in
    the except tuple as a second line of defense.
    """
    if isinstance(name, str) and name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError, TypeError):
            logger.warning(
                "Invalid timezone %r encountered; falling back to %s",
                name,
                DEFAULT_TIMEZONE,
            )
    return ZoneInfo(DEFAULT_TIMEZONE)


def shift_wall_clock(ts: int, tz: ZoneInfo, **delta) -> int:
    """
    Shift a timestamp by wall-clock time, preserving the clock reading across
    a DST transition.

    Naively adding 86400 to a timestamp is absolute-duration arithmetic: a
    09:00 daily reminder in Berlin would become 10:00 after crossing the
    March DST transition. This function adds the delta on the local naive
    wall clock and re-localizes, so 09:00 stays 09:00.

    Args:
        ts: starting Unix timestamp
        tz: target timezone
        **delta: forwarded to timedelta, e.g. days=1 / weeks=1
    """
    local_naive = datetime.fromtimestamp(ts, tz).replace(tzinfo=None)
    shifted = local_naive + timedelta(**delta)
    return int(shifted.replace(tzinfo=tz).timestamp())


def rebase_wall_clock(ts: int, old_tz: Optional[str], new_tz: Optional[str]) -> int:
    """
    Move a timestamp so it keeps its WALL CLOCK reading in a new timezone.

    A reminder's clock reading is what the user meant: "每天8点起床" means 8am
    wherever they are. After moving Beijing -> Berlin the reminder must fire at
    08:00 Berlin, not at 02:00 Berlin (which is what preserving the absolute
    instant would give).

    Reversible: rebasing back to the original zone restores the original value.
    Unusable zone names fall back to DEFAULT_TIMEZONE via resolve_tz rather than
    raising, so a corrupt stored value cannot abort a batch.

    Args:
        ts: original Unix timestamp
        old_tz: IANA name the timestamp was expressed in
        new_tz: IANA name to re-express it in

    Returns:
        int: the timestamp whose reading in new_tz equals ts's reading in old_tz
    """
    source = resolve_tz(old_tz)
    target = resolve_tz(new_tz)
    if source == target:
        return int(ts)

    reading = datetime.fromtimestamp(ts, source).replace(tzinfo=None)
    return int(reading.replace(tzinfo=target).timestamp())
