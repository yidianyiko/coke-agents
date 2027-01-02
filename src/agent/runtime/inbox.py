import asyncio
import copy
import inspect
import logging
import time
import uuid
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from agent.runtime.contracts import EventEnvelope, EventSource
from agent.runtime.store import RuntimeStoreProtocol

logger = logging.getLogger(__name__)


def _envelope_to_doc(envelope: EventEnvelope) -> Dict[str, Any]:
    return {
        "event_id": envelope.event_id,
        "conversation_id": envelope.conversation_id,
        "seq": envelope.seq,
        "source": envelope.source,
        "actor_user_id": envelope.actor_user_id,
        "character_id": envelope.character_id,
        "platform": envelope.platform,
        "source_message_id": envelope.source_message_id,
        "payload": envelope.payload_copy(),
        "created_at": envelope.created_at,
        "trust_level": envelope.trust_level,
        "chatroom_name": envelope.chatroom_name,
        "status": envelope.status,
    }


def _doc_to_envelope(doc: Mapping[str, Any]) -> EventEnvelope:
    return EventEnvelope.from_source(
        event_id=str(doc["event_id"]),
        conversation_id=str(doc["conversation_id"]),
        seq=int(doc["seq"]),
        source=doc["source"],
        actor_user_id=str(doc["actor_user_id"]),
        character_id=str(doc["character_id"]),
        platform=str(doc["platform"]),
        source_message_id=doc.get("source_message_id"),
        payload=copy.deepcopy(dict(doc.get("payload") or {})),
        created_at=float(doc["created_at"]),
        chatroom_name=doc.get("chatroom_name"),
        status=doc.get("status", "pending"),
    )


class SessionInbox:
    def __init__(
        self,
        store: RuntimeStoreProtocol,
        *,
        wakeup_notifier: Optional[Callable[[EventEnvelope], Any]] = None,
        acked_ttl_s: int = 86400 * 7,
    ) -> None:
        self.store = store
        self.wakeup_notifier = wakeup_notifier
        self.acked_ttl_s = acked_ttl_s

    def _notify_wakeup(self, envelope: EventEnvelope) -> None:
        if self.wakeup_notifier is None:
            return
        try:
            result = self.wakeup_notifier(envelope)
            if inspect.isawaitable(result):
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(result)
                except RuntimeError:
                    close = getattr(result, "close", None)
                    if callable(close):
                        close()
        except Exception:
            logger.exception(
                "SessionInbox wakeup_notifier failed for event_id=%s",
                envelope.event_id,
            )

    def enqueue(
        self,
        event_source: EventSource,
        conversation_id: str,
        actor_user_id: str,
        character_id: str,
        platform: str,
        payload: Mapping[str, Any],
        source_message_id: Optional[str] = None,
        chatroom_name: Optional[str] = None,
        created_at: Optional[float] = None,
        event_id: Optional[str] = None,
    ) -> EventEnvelope:
        seq = self.store.next_inbox_seq(conversation_id)
        ts = float(created_at) if created_at is not None else time.time()
        resolved_event_id = event_id or f"evt_{uuid.uuid4().hex}"
        envelope = EventEnvelope.from_source(
            event_id=resolved_event_id,
            conversation_id=conversation_id,
            seq=seq,
            source=event_source,
            actor_user_id=actor_user_id,
            character_id=character_id,
            platform=platform,
            payload=payload,
            created_at=ts,
            source_message_id=source_message_id,
            chatroom_name=chatroom_name,
            status="pending",
        )
        self.store.insert_inbox_event(_envelope_to_doc(envelope))
        self._notify_wakeup(envelope)
        return envelope

    def latest_seq(self, conversation_id: str) -> int:
        return self.store.latest_inbox_seq(conversation_id)

    def has_newer_events(self, conversation_id: str, consumed_seq: int) -> bool:
        return self.store.latest_inbox_seq(conversation_id) > consumed_seq

    def claim_pending(
        self,
        conversation_id: str,
        actor_user_id: Optional[str] = None,
        up_to_seq: Optional[int] = None,
    ) -> List[EventEnvelope]:
        docs = self.store.claim_inbox_events(
            conversation_id,
            actor_user_id=actor_user_id,
            up_to_seq=up_to_seq,
        )
        return [_doc_to_envelope(doc) for doc in docs]

    def ack(self, event_ids: Sequence[str]) -> int:
        if not event_ids:
            return 0
        return self.store.ack_inbox_events(
            list(event_ids),
            ttl_seconds=self.acked_ttl_s,
        )

    def expire(self, event_ids: Sequence[str]) -> int:
        if not event_ids:
            return 0
        return self.store.expire_inbox_events(
            list(event_ids),
            ttl_seconds=self.acked_ttl_s,
        )

    def drain_for_steer(
        self,
        conversation_id: str,
        consumed_seq: int,
    ) -> List[EventEnvelope]:
        docs = self.store.claim_inbox_events(
            conversation_id,
            after_seq=consumed_seq,
        )
        return [_doc_to_envelope(doc) for doc in docs]

    async def collect_debounce(
        self,
        conversation_id: str,
        debounce_s: float = 0.5,
        max_wait_s: float = 2.0,
        poll_s: float = 0.05,
        actor_user_id: Optional[str] = None,
    ) -> List[EventEnvelope]:
        pending = await asyncio.to_thread(
            self.store.list_pending_inbox_events,
            conversation_id,
            actor_user_id,
        )
        if not pending:
            return []
        last_seen_seq = max(int(item["seq"]) for item in pending)
        if debounce_s <= 0 or max_wait_s <= 0:
            return await asyncio.to_thread(
                self.claim_pending,
                conversation_id,
                actor_user_id,
                last_seen_seq,
            )
        start = time.monotonic()
        last_change = start
        while True:
            now = time.monotonic()
            remaining_debounce = debounce_s - (now - last_change)
            remaining_max = max_wait_s - (now - start)
            if remaining_debounce <= 0 or remaining_max <= 0:
                break
            sleep_for = min(poll_s, remaining_debounce, remaining_max)
            await asyncio.sleep(max(0.0, sleep_for))
            current_pending = await asyncio.to_thread(
                self.store.list_pending_inbox_events,
                conversation_id,
                actor_user_id,
            )
            if current_pending:
                current_max = max(int(item["seq"]) for item in current_pending)
                if current_max > last_seen_seq:
                    last_seen_seq = current_max
                    last_change = time.monotonic()
        return await asyncio.to_thread(
            self.claim_pending,
            conversation_id,
            actor_user_id,
            last_seen_seq,
        )
