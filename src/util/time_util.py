import sys

sys.path.append(".")
import re
import time
from calendar import monthrange
from datetime import datetime, timedelta

from util.log_util import get_logger
from util.timezone_util import resolve_tz, shift_wall_clock

logger = get_logger(__name__)




def validate_timestamp(value, field_name="timestamp", default_to_now=True):
    """
    Validate and convert a value to a valid Unix timestamp (int).

    Args:
        value: The value to validate (can be int, float, str, or None)
        field_name: Name of the field for logging purposes
        default_to_now: If True, return current time for invalid values;
                        if False, return None for invalid values

    Returns:
        int: Valid Unix timestamp, or None if invalid and default_to_now=False

    Examples:
        >>> validate_timestamp(1703500800)  # int
        1703500800
        >>> validate_timestamp(1703500800.5)  # float
        1703500800
        >>> validate_timestamp("1703500800")  # numeric string
        1703500800
        >>> validate_timestamp(None)  # None -> current time
        <current timestamp>
        >>> validate_timestamp("not_a_timestamp")  # invalid -> current time
        <current timestamp>
    """
    if value is None:
        if default_to_now:
            return int(time.time())
        return None

    if isinstance(value, int):
        if 946684800 <= value <= 4102444800:
            return value
        if 946684800000 <= value <= 4102444800000:
            return int(value / 1000)
        logger.warning(f"Timestamp {field_name} out of range: {value}")
        return int(time.time()) if default_to_now else None

    if isinstance(value, float):
        return validate_timestamp(int(value), field_name, default_to_now)

    if isinstance(value, str):
        try:
            numeric_value = float(value)
            return validate_timestamp(int(numeric_value), field_name, default_to_now)
        except (ValueError, TypeError):
            logger.warning(
                f"Invalid {field_name} string: '{value}', "
                f"{'using current time' if default_to_now else 'returning None'}"
            )
            return int(time.time()) if default_to_now else None

    logger.warning(
        f"Invalid {field_name} type: {type(value).__name__}, "
        f"{'using current time' if default_to_now else 'returning None'}"
    )
    return int(time.time()) if default_to_now else None


def safe_timestamp_compare(ts, reference, default_result=False):
    """
    Safely compare a timestamp with a reference value.

    Args:
        ts: Timestamp to compare (may be invalid)
        reference: Reference timestamp (int)
        default_result: Result to return if ts is invalid

    Returns:
        bool: True if ts <= reference, False otherwise, or default_result if invalid
    """
    validated_ts = validate_timestamp(ts, "compare_ts", default_to_now=False)
    if validated_ts is None:
        return default_result
    return validated_ts <= reference


def get_message_timestamp(message, default_to_now=True):
    """
    Extract and validate timestamp from a message dict.

    Checks 'input_timestamp' first, then 'expect_output_timestamp'.

    Args:
        message: Message dict
        default_to_now: If True, return current time if no valid timestamp found

    Returns:
        int: Valid timestamp, or None if not found and default_to_now=False
    """
    if not isinstance(message, dict):
        return int(time.time()) if default_to_now else None

    if "input_timestamp" in message:
        ts = validate_timestamp(
            message["input_timestamp"], "input_timestamp", default_to_now=False
        )
        if ts is not None:
            return ts

    if "expect_output_timestamp" in message:
        ts = validate_timestamp(
            message["expect_output_timestamp"],
            "expect_output_timestamp",
            default_to_now=False,
        )
        if ts is not None:
            return ts

    return int(time.time()) if default_to_now else None




_WEEK_CN: list[str] = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


def timestamp2str(timestamp: int, week: bool = False, *, tz: str | None = None) -> str:
    """Timestamp -> "2026年08月03日20时00分", optionally with the weekday.

    tz is an IANA name; omitting it falls back to DEFAULT_TIMEZONE.
    """
    dt_object = datetime.fromtimestamp(timestamp, resolve_tz(tz))
    result = dt_object.strftime("%Y年%m月%d日%H时%M分")

    if week:
        result = result + " " + _WEEK_CN[dt_object.weekday()]

    return result


def str2timestamp(
    time_str: str, format: str | None = None, *, tz: str | None = None
) -> int | None:
    """Wall-clock string -> timestamp. Supports Chinese and ISO formats when format is None."""
    text = str(time_str or "").strip()
    if not text:
        return None
    formats = (
        (format,)
        if format
        else (
            "%Y年%m月%d日%H时%M分",
            "%Y-%m-%d %H:%M",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%dT%H:%M",
            "%Y-%m-%dT%H:%M:%S",
        )
    )
    dt = None
    for fmt in formats:
        try:
            dt = datetime.strptime(text, fmt)
            break
        except Exception:
            continue
    if dt is None:
        return None

    return int(dt.replace(tzinfo=resolve_tz(tz)).timestamp())


def date2str(timestamp: int, week: bool = False, *, tz: str | None = None) -> str:
    """Timestamp -> "2026年08月03日", optionally with the weekday."""
    dt_object = datetime.fromtimestamp(timestamp, resolve_tz(tz))
    result = dt_object.strftime("%Y年%m月%d日")

    if week:
        result = result + " " + _WEEK_CN[dt_object.weekday()]

    return result


def _at_local_hour(base_dt: datetime, days: int, hour: int) -> int:
    """Timestamp for `hour`:00 local time, `days` days after base_dt."""
    target = (base_dt + timedelta(days=days)).replace(
        hour=hour, minute=0, second=0, microsecond=0
    )
    return int(target.timestamp())


def parse_relative_time(
    text: str, base_timestamp: int | None = None, *, tz: str | None = None
) -> int | None:
    """
    Parse a relative-time expression.

    Args:
        text: relative time text, e.g. "30分钟后", "2小时后", "明天"
        base_timestamp: base timestamp, defaults to now
        tz: IANA name used to localise the absolute-date patterns
            (明天/后天/下周); omitting it falls back to DEFAULT_TIMEZONE

    Returns:
        int: resolved timestamp, or None on failure
    """
    zone = resolve_tz(tz)
    if base_timestamp is None:
        base_timestamp = int(time.time())

    base_dt = datetime.fromtimestamp(base_timestamp, zone)

    patterns = [
        (r"(\d+)\s*分钟[后之]后?", lambda m: base_timestamp + int(m.group(1)) * 60),
        (
            r"(\d+)\s*[个]?小时[后之]后?",
            lambda m: base_timestamp + int(m.group(1)) * 3600,
        ),
        (
            r"(\d+)\s*[个]?钟头[后之]后?",
            lambda m: base_timestamp + int(m.group(1)) * 3600,
        ),
        (r"(\d+)\s*天[后之]后?", lambda m: base_timestamp + int(m.group(1)) * 86400),
        (
            r"明天",
            lambda m: _at_local_hour(base_dt, days=1, hour=9),
        ),
        (
            r"后天",
            lambda m: _at_local_hour(base_dt, days=2, hour=9),
        ),
        (
            r"下周",
            lambda m: _at_local_hour(base_dt, days=7, hour=9),
        ),
    ]

    for pattern, calculator in patterns:
        match = re.search(pattern, text)
        if match:
            return calculator(match)

    return None


def is_time_in_past(timestamp):
    """判断时间是否已过期"""
    return timestamp < int(datetime.now().timestamp())


def format_time_friendly(timestamp: int, *, tz: str | None = None) -> str:
    """
    Format a timestamp as friendly text.

    Args:
        timestamp: Unix timestamp
        tz: IANA name; omitting it falls back to DEFAULT_TIMEZONE

    Returns:
        str: friendly time text, e.g. "明天上午9点"
    """
    zone = resolve_tz(tz)
    dt = datetime.fromtimestamp(timestamp, zone)
    now = datetime.now(zone)

    days_diff = (dt.date() - now.date()).days

    hour = dt.hour
    minute = dt.minute

    if hour < 12:
        period = "上午"
    elif hour < 18:
        period = "下午"
        if hour > 12:
            hour = hour - 12
    else:
        period = "晚上"
        if hour > 12:
            hour = hour - 12

    time_str = f"{period}{hour}点"
    if minute > 0:
        time_str += f"{minute}分"

    if days_diff == 0:
        return f"今天{time_str}"
    elif days_diff == 1:
        return f"明天{time_str}"
    elif days_diff == 2:
        return f"后天{time_str}"
    elif days_diff < 7:
        weekday = _WEEK_CN[dt.weekday()]
        return f"{weekday}{time_str}"
    else:
        return f"{dt.month}月{dt.day}日{time_str}"


