import datetime
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from dateutil.rrule import rrulestr

from util.timezone_util import resolve_tz

_ALLOWED_FREQS = frozenset(
    {"DAILY", "WEEKLY", "MONTHLY", "YEARLY", "HOURLY", "MINUTELY"}
)
_ALLOWED_KEYS = frozenset(
    {
        "FREQ",
        "INTERVAL",
        "COUNT",
        "UNTIL",
        "BYMONTH",
        "BYMONTHDAY",
        "BYYEARDAY",
        "BYWEEKNO",
        "BYDAY",
        "BYHOUR",
        "BYMINUTE",
        "BYSECOND",
        "BYSETPOS",
        "WKST",
    }
)
_WEEKDAY_CN = {
    "MO": "周一",
    "TU": "周二",
    "WE": "周三",
    "TH": "周四",
    "FR": "周五",
    "SA": "周六",
    "SU": "周日",
}
_ISO_LOCAL_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?"
)


class RRuleError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_rrule(raw: str) -> str:
    text = str(raw or "").strip()
    if text.upper().startswith("RRULE:"):
        text = text[6:].strip()
    parts: List[str] = []
    for chunk in text.split(";"):
        piece = chunk.strip()
        if not piece:
            continue
        if "=" not in piece:
            raise RRuleError("invalid_rrule", f"Malformed RRULE segment: {piece!r}")
        key, val = piece.split("=", 1)
        parts.append(f"{key.strip().upper()}={val.strip().upper()}")
    if not parts:
        raise RRuleError("invalid_rrule", "RRULE cannot be empty")
    return ";".join(parts)


def parse_rrule_parts(norm: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for segment in norm.split(";"):
        key, val = segment.split("=", 1)
        out[key] = val
    return out


def validate_rrule(raw: str) -> Tuple[str, Dict[str, str]]:
    norm = normalize_rrule(raw)
    parts = parse_rrule_parts(norm)
    unknown = sorted(set(parts) - _ALLOWED_KEYS)
    if unknown:
        raise RRuleError("invalid_rrule", f"Unsupported RRULE keys: {unknown}")
    freq = parts.get("FREQ")
    if freq not in _ALLOWED_FREQS:
        raise RRuleError("invalid_rrule", f"Unsupported or missing FREQ: {freq!r}")

    interval = 1
    if "INTERVAL" in parts:
        try:
            interval = int(parts["INTERVAL"])
        except ValueError as exc:
            raise RRuleError("invalid_rrule", f"Invalid INTERVAL: {parts['INTERVAL']!r}") from exc
        if interval < 1:
            raise RRuleError("invalid_rrule", "INTERVAL must be >= 1")

    if "COUNT" in parts:
        try:
            count_val = int(parts["COUNT"])
        except ValueError as exc:
            raise RRuleError("invalid_rrule", f"Invalid COUNT: {parts['COUNT']!r}") from exc
        if count_val < 1:
            raise RRuleError("invalid_rrule", "COUNT must be >= 1")

    if freq == "MONTHLY" and "BYMONTHDAY" not in parts and "BYDAY" not in parts:
        raise RRuleError(
            "missing_month_day",
            "FREQ=MONTHLY requires BYMONTHDAY (e.g. 15 or -1) or BYDAY (e.g. MO,TU,WE,TH,FR with BYSETPOS=-1).",
        )

    if (
        freq == "MINUTELY"
        and interval < 60
        and "BYHOUR" not in parts
        and "COUNT" not in parts
        and "UNTIL" not in parts
    ):
        raise RRuleError(
            "frequency_too_high",
            "Unbounded MINUTELY recurrence with INTERVAL < 60 is not supported; add BYHOUR, COUNT, or UNTIL.",
        )

    try:
        rrulestr(f"DTSTART:20260101T090000\nRRULE:{norm}")
    except Exception as exc:
        raise RRuleError("invalid_rrule", f"Invalid RFC 5545 RRULE: {exc}") from exc

    return norm, parts


def parse_local_dtstart(dtstart_str: str) -> datetime.datetime:
    text = str(dtstart_str or "").strip()
    match = _ISO_LOCAL_RE.match(text)
    if not match:
        raise RRuleError(
            "invalid_dtstart",
            f"dtstart must be local ISO format YYYY-MM-DDTHH:MM:SS, got {dtstart_str!r}",
        )
    year, month, day, hour, minute, second = (
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)),
        int(match.group(4)),
        int(match.group(5)),
        int(match.group(6) or 0),
    )
    try:
        return datetime.datetime(year, month, day, hour, minute, second)
    except ValueError as exc:
        raise RRuleError("invalid_dtstart", f"Invalid calendar date/time: {exc}") from exc


def format_local_dtstart(dt: datetime.datetime) -> str:
    return dt.replace(tzinfo=None, microsecond=0).strftime("%Y-%m-%dT%H:%M:%S")


def compute_next_occurrences(
    dtstart_str: str,
    tz_name: Optional[str],
    rrule_str: Optional[str],
    *,
    after_ts: Optional[int] = None,
    count: int = 3,
    inclusive: bool = False,
) -> List[int]:
    if count <= 0:
        return []
    zone = resolve_tz(tz_name)
    start_naive = parse_local_dtstart(dtstart_str)
    if not rrule_str:
        ts = int(start_naive.replace(tzinfo=zone).timestamp())
        if after_ts is None:
            return [ts]
        if inclusive and ts >= after_ts:
            return [ts]
        if not inclusive and ts > after_ts:
            return [ts]
        return []

    norm, _ = validate_rrule(rrule_str)
    dtstart_ics = start_naive.strftime("%Y%m%dT%H%M%S")
    rule = rrulestr(f"DTSTART:{dtstart_ics}\nRRULE:{norm}")
    if after_ts is not None:
        after_local = datetime.datetime.fromtimestamp(int(after_ts), zone).replace(
            tzinfo=None
        )
        cur = rule.after(after_local, inc=inclusive)
    else:
        cur = rule.after(start_naive, inc=True)

    results: List[int] = []
    while cur is not None and len(results) < count:
        ts = int(cur.replace(tzinfo=zone).timestamp())
        if after_ts is None or (ts >= after_ts if inclusive else ts > after_ts):
            results.append(ts)
        cur = rule.after(cur, inc=False)
    return results


def format_occurrences_local(timestamps: Sequence[int], tz_name: Optional[str]) -> List[str]:
    zone = resolve_tz(tz_name)
    out: List[str] = []
    for ts in timestamps:
        dt = datetime.datetime.fromtimestamp(int(ts), zone)
        offset = dt.strftime("%z")
        offset_fmt = f"{offset[:3]}:{offset[3:]}" if len(offset) == 5 else offset
        out.append(f"{dt.strftime('%Y-%m-%d %H:%M')} {offset_fmt}")
    return out


def format_rrule_label(rrule_str: Optional[str]) -> str:
    if not rrule_str:
        return ""
    try:
        norm, parts = validate_rrule(rrule_str)
    except RRuleError:
        return str(rrule_str)
    freq = parts.get("FREQ", "")
    interval = int(parts.get("INTERVAL") or 1)
    byday = parts.get("BYDAY", "")
    bymonthday = parts.get("BYMONTHDAY", "")
    bysetpos = parts.get("BYSETPOS", "")
    if freq == "MONTHLY":
        if byday == "MO,TU,WE,TH,FR" and bysetpos == "-1":
            return "每月最后一个工作日" if interval == 1 else f"每{interval}个月最后一个工作日"
        if bymonthday == "-1":
            return "每月最后一天" if interval == 1 else f"每{interval}个月最后一天"
        if bymonthday:
            prefix = "每月" if interval == 1 else f"每{interval}个月"
            return f"{prefix}{bymonthday}日"
        return norm
    if freq == "DAILY":
        base = "每天" if interval == 1 else f"每{interval}天"
        if "BYHOUR" in parts:
            return f"{base}时段重复"
        return base
    if freq == "WEEKLY":
        prefix = "每周" if interval == 1 else f"每{interval}周"
        if byday:
            days = "/".join(_WEEKDAY_CN.get(d, d) for d in byday.split(","))
            return f"{prefix}{days}"
        return prefix
    if freq == "YEARLY":
        prefix = "每年" if interval == 1 else f"每{interval}年"
        if "BYMONTH" in parts and bymonthday:
            return f"{prefix}{parts['BYMONTH']}月{bymonthday}日"
        return prefix
    if freq == "HOURLY":
        return "每小时" if interval == 1 else f"每{interval}小时"
    if freq == "MINUTELY":
        return f"每{interval}分钟"
    return norm


def legacy_recurrence_to_rrule(doc: Mapping[str, Any]) -> Optional[str]:
    existing = doc.get("rrule")
    if isinstance(existing, str) and existing.strip():
        return normalize_rrule(existing)
    rec = doc.get("recurrence")
    if not isinstance(rec, Mapping) or not rec.get("enabled"):
        return None
    rec_type = str(rec.get("type") or "").lower()
    interval = max(1, int(rec.get("interval") or 1))
    parts: List[str] = []
    period = doc.get("time_period")
    if rec_type == "interval" and isinstance(period, Mapping) and period.get("enabled"):
        start_h = int(str(period.get("start_time") or "09:00").split(":")[0])
        end_h = int(str(period.get("end_time") or "18:00").split(":")[0])
        hours = ",".join(str(h) for h in range(start_h, max(start_h + 1, end_h)))
        parts.extend(["FREQ=DAILY", f"BYHOUR={hours}"])
        if interval == 30:
            parts.append("BYMINUTE=0,30")
        elif interval == 60:
            parts.append("BYMINUTE=0")
        else:
            mins = ",".join(str(m) for m in range(0, 60, max(1, interval)))
            parts.append(f"BYMINUTE={mins}")
        active_days = period.get("active_days")
        day_map = {1: "MO", 2: "TU", 3: "WE", 4: "TH", 5: "FR", 6: "SA", 7: "SU"}
        if isinstance(active_days, Sequence) and active_days:
            byday = ",".join(day_map[int(d)] for d in active_days if int(d) in day_map)
            if byday:
                parts.append(f"BYDAY={byday}")
        return ";".join(parts)
    freq_map = {
        "daily": "DAILY",
        "weekly": "WEEKLY",
        "monthly": "MONTHLY",
        "yearly": "YEARLY",
        "hourly": "HOURLY",
        "interval": "MINUTELY",
    }
    freq = freq_map.get(rec_type)
    if not freq:
        return None
    parts.append(f"FREQ={freq}")
    if interval > 1:
        parts.append(f"INTERVAL={interval}")
    if freq == "MONTHLY":
        month_day = rec.get("month_day")
        if month_day == "last":
            parts.append("BYMONTHDAY=-1")
        elif isinstance(month_day, int) and 1 <= month_day <= 31:
            parts.append(f"BYMONTHDAY={month_day}")
        else:
            ts = doc.get("next_trigger_time")
            if ts is not None:
                dt = datetime.datetime.fromtimestamp(int(ts), resolve_tz(doc.get("timezone")))
                parts.append(f"BYMONTHDAY={dt.day}")
    elif freq == "YEARLY":
        year_day = rec.get("year_day")
        if isinstance(year_day, Mapping) and year_day.get("month") and year_day.get("date"):
            parts.append(f"BYMONTH={int(year_day['month'])}")
            parts.append(f"BYMONTHDAY={int(year_day['date'])}")
    max_count = rec.get("max_count")
    if isinstance(max_count, int) and max_count > 0:
        parts.append(f"COUNT={max_count}")
    return ";".join(parts)
