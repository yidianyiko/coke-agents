import asyncio
import datetime

from agent.runtime.locks import LeaseNotAcquiredError, SessionLease, SessionLeaseManager
from agent.runtime.store import InMemoryRuntimeStore


class ManualClock:
    def __init__(self, start: datetime.datetime) -> None:
        self.now = start

    def __call__(self) -> datetime.datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + datetime.timedelta(seconds=seconds)


def test_acquire_renew_release_and_mutual_exclusion():
    start = datetime.datetime(2026, 12, 31, 12, 0, 0, tzinfo=datetime.timezone.utc)
    clock = ManualClock(start)
    store = InMemoryRuntimeStore()
    manager = SessionLeaseManager(store, clock=clock)

    lease_a = manager.acquire("conv_1", owner_id="worker_a", timeout_s=60)
    assert lease_a is not None
    assert lease_a.fencing_version == 1
    assert manager.verify(lease_a) is True

    assert manager.acquire("conv_1", owner_id="worker_b", timeout_s=60) is None

    clock.advance(30)
    assert manager.renew(lease_a, timeout_s=60) is True
    assert manager.verify(lease_a) is True

    wrong_lease = SessionLease(
        conversation_id="conv_1",
        lock_id="wrong-lock-id",
        owner_id="worker_b",
        fencing_version=lease_a.fencing_version,
        expires_at=lease_a.expires_at,
    )
    assert manager.release(wrong_lease) is False
    assert manager.verify(lease_a) is True

    assert manager.release(lease_a) is True
    assert manager.verify(lease_a) is False


def test_verify_fails_closed_on_missing_none_expired_and_store_error():
    start = datetime.datetime(2026, 12, 31, 12, 0, 0, tzinfo=datetime.timezone.utc)
    clock = ManualClock(start)
    store = InMemoryRuntimeStore()
    manager = SessionLeaseManager(store, clock=clock)

    assert manager.verify(None) is False
    assert (
        manager.verify(
            SessionLease(
                conversation_id="conv_1",
                lock_id="",
                owner_id="w1",
                fencing_version=1,
                expires_at=start + datetime.timedelta(seconds=60),
            )
        )
        is False
    )
    assert (
        manager.verify(
            SessionLease(
                conversation_id="conv_1",
                lock_id="tok",
                owner_id="w1",
                fencing_version=0,
                expires_at=start + datetime.timedelta(seconds=60),
            )
        )
        is False
    )

    lease = manager.acquire("conv_1", owner_id="w1", timeout_s=10)
    assert lease is not None
    clock.advance(11)
    assert manager.verify(lease) is False
    assert manager.renew(lease, timeout_s=60) is False

    class BrokenStore(InMemoryRuntimeStore):
        def get_lock(self, resource_id: str):
            raise RuntimeError("mongo unavailable")

    broken_manager = SessionLeaseManager(BrokenStore(), clock=clock)
    assert broken_manager.verify(lease) is False


def test_fencing_version_persists_monotonically_after_lock_doc_deletion():
    start = datetime.datetime(2026, 12, 31, 12, 0, 0, tzinfo=datetime.timezone.utc)
    clock = ManualClock(start)
    store = InMemoryRuntimeStore()
    manager = SessionLeaseManager(store, clock=clock)

    lease_1 = manager.acquire("conv_1", owner_id="w1", timeout_s=10)
    assert lease_1 is not None
    assert lease_1.fencing_version == 1

    store.delete_lock(manager.resource_id("conv_1"))
    assert manager.verify(lease_1) is False
    assert store.get_fencing_version("conv_1") == 1

    lease_2 = manager.acquire("conv_1", owner_id="w2", timeout_s=10)
    assert lease_2 is not None
    assert lease_2.fencing_version == 2
    assert manager.verify(lease_1) is False
    assert manager.verify(lease_2) is True

    assert manager.renew(lease_1, timeout_s=60) is False
    assert store.conditional_update_conversation("conv_1", 1, {"winner": "w1"}) is False
    assert store.conditional_update_conversation("conv_1", 2, {"winner": "w2"}) is True


def test_acquire_reclaims_expired_lock_and_bumps_fencing():
    start = datetime.datetime(2026, 12, 31, 12, 0, 0, tzinfo=datetime.timezone.utc)
    clock = ManualClock(start)
    store = InMemoryRuntimeStore()
    manager = SessionLeaseManager(store, clock=clock)

    lease_1 = manager.acquire("conv_1", owner_id="w1", timeout_s=5)
    assert lease_1 is not None
    assert lease_1.fencing_version == 1

    clock.advance(6)
    lease_2 = manager.acquire("conv_1", owner_id="w2", timeout_s=30)
    assert lease_2 is not None
    assert lease_2.fencing_version == 2
    assert manager.verify(lease_1) is False
    assert manager.verify(lease_2) is True


async def test_heartbeat_loop_renews_and_triggers_on_lost():
    store = InMemoryRuntimeStore()
    manager = SessionLeaseManager(store)
    lease = await manager.acquire_async("conv_1", owner_id="w1", timeout_s=30)
    assert lease is not None

    initial_exp = store.get_lock(manager.resource_id("conv_1"))["expires_at"]
    stop = asyncio.Event()
    lost = []

    task = asyncio.create_task(
        manager.heartbeat_loop(
            lease,
            interval_s=0.03,
            timeout_s=60,
            on_lost=lambda dead: lost.append(dead.lock_id),
            stop_event=stop,
        )
    )
    await asyncio.sleep(0.06)
    renewed_exp = store.get_lock(manager.resource_id("conv_1"))["expires_at"]
    assert renewed_exp > initial_exp
    assert lost == []

    store.delete_lock(manager.resource_id("conv_1"))
    await asyncio.sleep(0.08)
    await task
    assert lost == [lease.lock_id]


async def test_lease_context_releases_and_rejects_contention():
    store = InMemoryRuntimeStore()
    manager = SessionLeaseManager(store)

    async with manager.lease_context(
        "conv_1",
        owner_id="w1",
        timeout_s=10,
        heartbeat_interval_s=0.04,
    ) as lease:
        assert await manager.verify_async(lease) is True
        try:
            async with manager.lease_context("conv_1", owner_id="w2", timeout_s=10):
                raise AssertionError("second acquire should have failed")
        except LeaseNotAcquiredError:
            pass

    assert await manager.verify_async(lease) is False
