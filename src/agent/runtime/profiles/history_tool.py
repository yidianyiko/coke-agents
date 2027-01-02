from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Union

from agent.runtime.contracts import ACTION_CLASS_READ, CapabilitySpec, ScopeContext

HistoryLoader = Callable[
    ...,
    Union[Sequence[Mapping[str, Any]], Mapping[str, Any]],
]

_DEFAULT_LIMIT = 20
_DEFAULT_MAX_LIMIT = 50
_MAX_CONTENT_CHARS = 500
_ALLOWED_ENTRY_KEYS = (
    "message_id",
    "role",
    "sender_id",
    "from_nickname",
    "message",
    "content",
    "message_type",
    "timestamp",
    "time_str",
)


def sanitize_history_entry(entry: Mapping[str, Any]) -> Dict[str, Any]:
    sanitized: Dict[str, Any] = {}
    for key in _ALLOWED_ENTRY_KEYS:
        if key not in entry or entry[key] is None:
            continue
        value = entry[key]
        if key in ("message", "content") and isinstance(value, str):
            if len(value) > _MAX_CONTENT_CHARS:
                value = value[:_MAX_CONTENT_CHARS] + "..."
        sanitized[key] = value
    if "content" not in sanitized and "message" in sanitized:
        sanitized["content"] = sanitized["message"]
    return sanitized


def default_history_loader(
    conversation_id: str,
    user_id: str,
    *,
    offset: int = 0,
    limit: int = _DEFAULT_LIMIT,
) -> Dict[str, Any]:
    from dao.conversation_dao import ConversationDAO

    dao = ConversationDAO()
    try:
        conversation = dao.get_conversation_by_id(conversation_id)
    finally:
        dao.close()

    if not conversation:
        return {"messages": [], "total": 0}

    talkers = conversation.get("talkers") or []
    talker_ids = {
        str(item.get("id"))
        for item in talkers
        if isinstance(item, Mapping) and item.get("id") is not None
    }
    if user_id and talker_ids and user_id not in talker_ids:
        return {"messages": [], "total": 0}

    info = conversation.get("conversation_info") or {}
    history = info.get("chat_history") or []
    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(_DEFAULT_MAX_LIMIT, int(limit)))
    page = [
        dict(item)
        for item in history[safe_offset : safe_offset + safe_limit]
        if isinstance(item, Mapping)
    ]
    return {"messages": page, "total": len(history)}


def _is_entry_in_scope(entry: Mapping[str, Any], scope: ScopeContext) -> bool:
    entry_conv = entry.get("conversation_id")
    if entry_conv is not None and str(entry_conv) != scope.conversation_id:
        return False
    entry_owner = entry.get("owner_user_id")
    if entry_owner is not None and str(entry_owner) != scope.user_id:
        return False
    entry_tenant = entry.get("tenant_user_id")
    if entry_tenant is not None and str(entry_tenant) != scope.user_id:
        return False
    return True


def fetch_history_page(
    scope: ScopeContext,
    *,
    offset: int = 0,
    limit: int = _DEFAULT_LIMIT,
    keyword: Optional[str] = None,
    history_loader: Optional[HistoryLoader] = None,
    max_limit: int = _DEFAULT_MAX_LIMIT,
) -> Dict[str, Any]:
    if not scope.conversation_id or not scope.user_id:
        return {
            "ok": False,
            "reason": "missing_scope",
            "messages": [],
            "total": 0,
            "has_more": False,
            "next_offset": None,
        }

    if ACTION_CLASS_READ not in scope.allowed_action_classes:
        return {
            "ok": False,
            "reason": "action_not_allowed",
            "messages": [],
            "total": 0,
            "has_more": False,
            "next_offset": None,
        }

    safe_max = max(1, int(max_limit))
    safe_offset = max(0, int(offset))
    safe_limit = max(1, min(safe_max, int(limit)))
    loader = history_loader if history_loader is not None else default_history_loader

    raw_result = loader(
        scope.conversation_id,
        scope.user_id,
        offset=safe_offset,
        limit=safe_limit,
    )

    if isinstance(raw_result, Mapping):
        raw_messages = raw_result.get("messages") or []
        reported_total = raw_result.get("total")
        scoped_messages = [
            item
            for item in raw_messages
            if isinstance(item, Mapping) and _is_entry_in_scope(item, scope)
        ]
        if keyword and keyword.strip():
            needle = keyword.strip().lower()
            scoped_messages = [
                item
                for item in scoped_messages
                if needle in str(item.get("message") or item.get("content") or "").lower()
            ]
            total = len(scoped_messages)
        else:
            total = (
                int(reported_total)
                if isinstance(reported_total, int) and reported_total >= len(scoped_messages)
                else len(scoped_messages)
            )
        page_raw = scoped_messages[:safe_limit]
    else:
        scoped_all = [
            item
            for item in (raw_result or [])
            if isinstance(item, Mapping) and _is_entry_in_scope(item, scope)
        ]
        if keyword and keyword.strip():
            needle = keyword.strip().lower()
            scoped_all = [
                item
                for item in scoped_all
                if needle in str(item.get("message") or item.get("content") or "").lower()
            ]
        total = len(scoped_all)
        page_raw = scoped_all[safe_offset : safe_offset + safe_limit]

    page = [sanitize_history_entry(item) for item in page_raw]
    has_more = (safe_offset + len(page)) < total
    return {
        "ok": True,
        "conversation_id": scope.conversation_id,
        "user_id": scope.user_id,
        "offset": safe_offset,
        "limit": safe_limit,
        "total": total,
        "has_more": has_more,
        "next_offset": (safe_offset + len(page)) if has_more else None,
        "messages": page,
    }


def make_history_lookup_fn(
    scope: ScopeContext,
    history_loader: Optional[HistoryLoader] = None,
    max_limit: int = _DEFAULT_MAX_LIMIT,
) -> Callable[..., Dict[str, Any]]:
    def history_page(
        offset: int = 0,
        limit: int = _DEFAULT_LIMIT,
        keyword: Optional[str] = None,
    ) -> Dict[str, Any]:
        return fetch_history_page(
            scope,
            offset=offset,
            limit=limit,
            keyword=keyword,
            history_loader=history_loader,
            max_limit=max_limit,
        )

    return history_page


def build_history_capability() -> CapabilitySpec:
    return CapabilitySpec(
        action_id="history.page",
        domain="history",
        summary="Read a scoped, paginated slice of the current conversation history.",
        contract_doc=(
            "Read-only paginated lookup bound to scope.conversation_id and scope.user_id. "
            "Parameters: offset (int >= 0), limit (1..50), optional keyword filter."
        ),
        mutating=False,
        idempotent=True,
        retryable=True,
        resource_class="conversation_history",
        action_class=ACTION_CLASS_READ,
        timeout_s=10.0,
        allowed_sources=frozenset({"user", "task_report", "wake_trigger", "system"}),
        args_schema={
            "type": "object",
            "properties": {
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                "keyword": {"type": "string"},
            },
        },
        requires_contract_read=False,
    )
