import time
import uuid
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from agent.runtime.contracts import EventEnvelope, EventSource


def _map_message_source_to_event_source(message_source: str) -> EventSource:
    if message_source == "user":
        return "user_message"
    if message_source == "reminder":
        return "wake_trigger"
    if message_source == "future":
        return "wake_trigger"
    if message_source == "task_report":
        return "task_report"
    return "external_data"


def _build_event_envelopes(
    *,
    input_messages: Sequence[Any],
    message_source: str,
    metadata: Optional[Mapping[str, Any]],
    user: Mapping[str, Any],
    character: Mapping[str, Any],
    conversation: Mapping[str, Any],
    conversation_id: str,
) -> List[EventEnvelope]:
    event_source = _map_message_source_to_event_source(message_source)
    actor_user_id = str(user.get("_id") or "")
    character_id = str(character.get("_id") or "")
    platform = str(conversation.get("platform") or "wechat")
    chatroom_name = conversation.get("chatroom_name")
    meta = dict(metadata or {})
    now_ts = time.time()

    envelopes: List[EventEnvelope] = []
    messages = list(input_messages or [])
    if not messages and message_source in ("reminder", "future"):
        payload: Dict[str, Any] = dict(meta)
        payload["kind"] = "due_reminder" if message_source == "reminder" else "proactive_checkin"
        payload["must_deliver"] = message_source == "reminder"
        envelopes.append(
            EventEnvelope.from_source(
                event_id=f"ev_{uuid.uuid4().hex[:12]}",
                conversation_id=conversation_id,
                seq=1,
                source=event_source,
                actor_user_id=actor_user_id,
                character_id=character_id,
                platform=platform,
                payload=payload,
                created_at=now_ts,
                source_message_id=None,
                chatroom_name=str(chatroom_name) if chatroom_name else None,
            )
        )
        return envelopes

    for idx, msg in enumerate(messages, start=1):
        if isinstance(msg, Mapping):
            msg_dict = dict(msg)
            msg_id = (
                msg_dict.get("_id")
                or msg_dict.get("message_id")
                or msg_dict.get("source_message_id")
            )
            msg_actor = str(msg_dict.get("actor_user_id") or msg_dict.get("from_id") or actor_user_id)
            seq = int(msg_dict.get("seq") or idx)
            created_at = float(msg_dict.get("input_timestamp") or msg_dict.get("created_at") or now_ts)
            payload = dict(msg_dict)
        else:
            msg_id = None
            msg_actor = actor_user_id
            seq = idx
            created_at = now_ts
            payload = {"message": str(msg)}

        if message_source == "reminder":
            payload.pop("message", None)
            payload.update(meta)
            payload["kind"] = "due_reminder"
            payload["must_deliver"] = True
        elif message_source == "future":
            payload.pop("message", None)
            payload.update(meta)
            payload.setdefault("kind", "proactive_checkin")
            payload.setdefault("must_deliver", False)
        elif meta:
            payload.setdefault("metadata", dict(meta))

        envelopes.append(
            EventEnvelope.from_source(
                event_id=str(payload.get("event_id") or f"ev_{uuid.uuid4().hex[:12]}"),
                conversation_id=conversation_id,
                seq=seq,
                source=event_source,
                actor_user_id=msg_actor,
                character_id=character_id,
                platform=platform,
                payload=payload,
                created_at=created_at,
                source_message_id=str(msg_id) if msg_id is not None else None,
                chatroom_name=str(chatroom_name) if chatroom_name else None,
            )
        )
    return envelopes


async def run_turn_compat(
    service: Any,
    *,
    user: Mapping[str, Any],
    character: Mapping[str, Any],
    conversation: Mapping[str, Any],
    input_messages: Sequence[Any],
    message_source: str = "user",
    metadata: Optional[Mapping[str, Any]] = None,
    lock_id: Optional[str] = None,
    external_lock_id: Optional[str] = None,
    conversation_id: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any], bool, bool]:
    resolved_conv_id = str(conversation_id or conversation.get("_id") or "")
    envelopes = _build_event_envelopes(
        input_messages=input_messages,
        message_source=message_source,
        metadata=metadata,
        user=user,
        character=character,
        conversation=conversation,
        conversation_id=resolved_conv_id,
    )
    run_meta = dict(metadata or {})
    run_meta.setdefault("message_source", message_source)

    result = await service.run_turn(
        events=envelopes,
        user=user,
        character=character,
        conversation=conversation,
        lock_id=lock_id,
        external_lock_id=external_lock_id,
        conversation_id=resolved_conv_id,
        metadata=run_meta,
    )

    context: Dict[str, Any] = {
        "user": dict(user),
        "character": dict(character),
        "conversation": dict(conversation),
        "message_source": message_source,
        "system_message_metadata": dict(metadata or {}),
        "logical_turn_key": result.logical_turn_key,
        "turn_outcome": result.outcome,
        "due_reminder_delivered": result.due_reminder_delivered,
        "turn_degraded": (
            result.turn_state.turn_degraded if result.turn_state is not None else None
        ),
    }
    return (
        list(result.persisted_messages),
        context,
        bool(result.is_rollback),
        bool(result.is_content_blocked),
    )
