import re
import secrets
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

SENSITIVE_QUERY_REPLACEMENT = "[REDACTED_QUERY]"

_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_CHINA_ID_RE = re.compile(r"(?<!\d)(\d{6}(?:19|20)\d{2}\d{7}[\dXx])(?!\d)")
_WXID_RE = re.compile(r"\b(wxid_[A-Za-z0-9_-]{6,})\b")
_ORDER_RE = re.compile(
    r"\b((?:ORD|ORDER|PAY|TRADE|TXN|NO)[-_]?[A-Za-z0-9]{8,})\b",
    re.IGNORECASE,
)
_LONG_NUMBER_RE = re.compile(r"(?<!\d)(\d{12,})(?!\d)")
_URL_RE = re.compile(r"https?://[^\s<>'\"]+")
_ADDRESS_RE = re.compile(
    r"([\u4e00-\u9fff]{2,}(?:省|市|区|县|镇|街道|路|号|室)[\u4e00-\u9fff0-9A-Za-z#\-]{2,})"
)

_SENSITIVE_QUERY_PATTERNS = (
    _PHONE_RE,
    _EMAIL_RE,
    _CHINA_ID_RE,
    _WXID_RE,
    _ORDER_RE,
    _LONG_NUMBER_RE,
)

_SENSITIVE_URL_KEYS = {
    "access_token",
    "auth",
    "code",
    "key",
    "order_no",
    "password",
    "pay_id",
    "secret",
    "session",
    "sig",
    "signature",
    "ticket",
    "token",
    "trade_no",
    "uid",
}


def _mask_middle(value: str, prefix: int = 3, suffix: int = 4) -> str:
    if len(value) <= prefix + suffix:
        return "*" * len(value)
    return f"{value[:prefix]}****{value[-suffix:]}"


def _sanitize_url(match: re.Match[str]) -> str:
    url = match.group(0)
    try:
        parts = urlsplit(url)
    except ValueError:
        return "[URL_REDACTED]"

    safe_query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key.lower() in _SENSITIVE_URL_KEYS or is_sensitive_query(value):
            safe_query.append((key, "[REDACTED]"))
        else:
            safe_query.append((key, value))
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(safe_query), parts.fragment)
    )


def sanitize_text(value: object) -> str:
    text = "" if value is None else str(value)
    text = _URL_RE.sub(_sanitize_url, text)
    text = _PHONE_RE.sub(lambda m: _mask_middle(m.group(1), 3, 4), text)
    text = _EMAIL_RE.sub(lambda m: f"{m.group(1)[:2]}***@{m.group(2)}", text)
    text = _CHINA_ID_RE.sub(lambda m: _mask_middle(m.group(1), 3, 4), text)
    text = _WXID_RE.sub(lambda m: _mask_middle(m.group(1), 5, 4), text)
    text = _ORDER_RE.sub(lambda m: _mask_middle(m.group(1), 3, 4), text)
    text = _LONG_NUMBER_RE.sub(lambda m: _mask_middle(m.group(1), 3, 4), text)
    text = _ADDRESS_RE.sub("[ADDRESS_REDACTED]", text)
    return text


def is_sensitive_query(query: str) -> bool:
    normalized = (query or "").strip()
    if not normalized:
        return False
    if _URL_RE.search(normalized):
        try:
            parts = urlsplit(normalized)
            for key, value in parse_qsl(parts.query, keep_blank_values=True):
                if key.lower() in _SENSITIVE_URL_KEYS or any(
                    pattern.search(value) for pattern in _SENSITIVE_QUERY_PATTERNS
                ):
                    return True
        except ValueError:
            return True
    return any(pattern.search(normalized) for pattern in _SENSITIVE_QUERY_PATTERNS)


def redact_query(query: str) -> str:
    if is_sensitive_query(query):
        return SENSITIVE_QUERY_REPLACEMENT
    return sanitize_text((query or "").strip())


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)
