import asyncio
import datetime
import inspect
import logging
import uuid
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Optional

from agent.runtime.store import RuntimeStoreProtocol, ensure_utc, utc_now

logger = logging.getLogger(__name__)


class LeaseNotAcquiredError(TimeoutError):
    pass


@dataclass(frozen=True)
class SessionLease:
    conversation_id: str
    lock_id: str
    owner_id: str
    fencing_version: int
    expires_at: datetime.datetime
    owned: bool = True


class SessionLeaseManager:
    def __init__(
        self,
        store: RuntimeStoreProtocol,
        *,
        resource_type: str = "conversation",
        clock: Callable[[], datetime.datetime] = utc_now,
    ) -> None:
        self.store = store
        self.resource_type = resource_type
        self._clock = clock

    def resource_id(self, conversation_id: str) -> str:
        return f"{self.resource_type}:{conversation_id}"

    def acquire(
        self,
        conversation_id: str,
        owner_id: Optional[str] = None,
        timeout_s: float = 180.0,
        existing_lock_id: Optional[str] = None,
    ) -> Optional[SessionLease]:
        if not conversation_id:
            return None
        resolved_owner = owner_id or str(uuid.uuid4())
        now = ensure_utc(self._clock())
        expires_at = now + datetime.timedelta(seconds=timeout_s)
        res_id = self.resource_id(conversation_id)
        if existing_lock_id:
            existing = self.store.get_lock(res_id)
            if existing is None or existing.get("lock_id") != existing_lock_id:
                return None
            exp = existing.get("expires_at")
            if exp is not None and ensure_utc(exp) <= now:
                return None
            fencing_version = self.store.next_fencing_version(conversation_id)
            self.store.renew_lock(res_id, existing_lock_id, expires_at, now=now)
            return SessionLease(
                conversation_id=conversation_id,
                lock_id=existing_lock_id,
                owner_id=str(existing.get("owner_id") or resolved_owner),
                fencing_version=fencing_version,
                expires_at=expires_at,
                owned=False,
            )
        lock_id = str(uuid.uuid4())
        doc = {
            "resource_id": res_id,
            "lock_id": lock_id,
            "owner_id": resolved_owner,
            "created_at": now,
            "expires_at": expires_at,
            "resource_type": self.resource_type,
        }
        inserted = self.store.insert_lock(doc, now=now)
        if not inserted:
            return None
        try:
            fencing_version = self.store.next_fencing_version(conversation_id)
        except Exception:
            with suppress(Exception):
                self.store.delete_lock(res_id, lock_id=lock_id)
            raise
        return SessionLease(
            conversation_id=conversation_id,
            lock_id=lock_id,
            owner_id=resolved_owner,
            fencing_version=fencing_version,
            expires_at=expires_at,
        )

    def renew(
        self,
        lease: Optional[SessionLease],
        timeout_s: float = 180.0,
    ) -> bool:
        if lease is None or not lease.lock_id or not lease.conversation_id:
            return False
        if lease.fencing_version <= 0:
            return False
        try:
            current_version = self.store.get_fencing_version(lease.conversation_id)
            if current_version != lease.fencing_version:
                return False
            now = ensure_utc(self._clock())
            new_expires_at = now + datetime.timedelta(seconds=timeout_s)
            return self.store.renew_lock(
                self.resource_id(lease.conversation_id),
                lease.lock_id,
                new_expires_at,
                now=now,
            )
        except Exception:
            logger.exception(
                "SessionLease renew failed closed for conversation=%s",
                lease.conversation_id,
            )
            return False

    def release(self, lease: Optional[SessionLease]) -> bool:
        if lease is None or not lease.lock_id or not lease.conversation_id:
            return False
        if not lease.owned:
            return False
        return self.store.delete_lock(
            self.resource_id(lease.conversation_id),
            lock_id=lease.lock_id,
        )

    def verify(self, lease: Optional[SessionLease]) -> bool:
        if lease is None:
            return False
        if not lease.lock_id or not lease.conversation_id:
            return False
        if lease.fencing_version <= 0:
            return False
        try:
            doc = self.store.get_lock(self.resource_id(lease.conversation_id))
            if doc is None:
                return False
            if doc.get("lock_id") != lease.lock_id:
                return False
            now = ensure_utc(self._clock())
            if ensure_utc(doc["expires_at"]) <= now:
                return False
            current_version = self.store.get_fencing_version(lease.conversation_id)
            return current_version == lease.fencing_version
        except Exception:
            logger.exception(
                "SessionLease verify failed closed for conversation=%s",
                lease.conversation_id,
            )
            return False

    async def acquire_async(
        self,
        conversation_id: str,
        owner_id: Optional[str] = None,
        timeout_s: float = 180.0,
        existing_lock_id: Optional[str] = None,
    ) -> Optional[SessionLease]:
        return await asyncio.to_thread(
            self.acquire,
            conversation_id,
            owner_id,
            timeout_s,
            existing_lock_id,
        )

    async def renew_async(
        self,
        lease: Optional[SessionLease],
        timeout_s: float = 180.0,
    ) -> bool:
        return await asyncio.to_thread(self.renew, lease, timeout_s)

    async def release_async(self, lease: Optional[SessionLease]) -> bool:
        return await asyncio.to_thread(self.release, lease)

    async def verify_async(self, lease: Optional[SessionLease]) -> bool:
        return await asyncio.to_thread(self.verify, lease)

    async def _invoke_on_lost(
        self,
        on_lost: Optional[Callable[[SessionLease], Any]],
        lease: SessionLease,
    ) -> None:
        if on_lost is None:
            return
        try:
            result = on_lost(lease)
            if inspect.isawaitable(result):
                await result
        except Exception:
            logger.exception(
                "SessionLease on_lost callback failed for conversation=%s",
                lease.conversation_id,
            )

    async def heartbeat_loop(
        self,
        lease: SessionLease,
        *,
        interval_s: float = 30.0,
        timeout_s: float = 180.0,
        on_lost: Optional[Callable[[SessionLease], Any]] = None,
        stop_event: Optional[asyncio.Event] = None,
    ) -> None:
        try:
            while True:
                if stop_event is not None:
                    if stop_event.is_set():
                        return
                    try:
                        await asyncio.wait_for(
                            stop_event.wait(),
                            timeout=interval_s,
                        )
                        return
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(interval_s)
                renewed = await self.renew_async(lease, timeout_s=timeout_s)
                if not renewed:
                    await self._invoke_on_lost(on_lost, lease)
                    return
        except asyncio.CancelledError:
            raise

    @asynccontextmanager
    async def lease_context(
        self,
        conversation_id: str,
        owner_id: Optional[str] = None,
        timeout_s: float = 180.0,
        heartbeat_interval_s: Optional[float] = None,
        on_lost: Optional[Callable[[SessionLease], Any]] = None,
    ) -> AsyncIterator[SessionLease]:
        lease = await self.acquire_async(
            conversation_id,
            owner_id=owner_id,
            timeout_s=timeout_s,
        )
        if lease is None:
            raise LeaseNotAcquiredError(
                f"Failed to acquire session lease for conversation={conversation_id}"
            )
        interval = (
            heartbeat_interval_s
            if heartbeat_interval_s is not None
            else max(0.05, min(timeout_s / 3.0, 30.0))
        )
        stop_event = asyncio.Event()
        heartbeat_task = asyncio.create_task(
            self.heartbeat_loop(
                lease,
                interval_s=interval,
                timeout_s=timeout_s,
                on_lost=on_lost,
                stop_event=stop_event,
            )
        )
        try:
            yield lease
        finally:
            stop_event.set()
            heartbeat_task.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat_task
            await self.release_async(lease)
