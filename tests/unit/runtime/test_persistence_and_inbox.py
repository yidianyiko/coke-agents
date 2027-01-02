import asyncio
import datetime
import time
import uuid

import pytest
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError

from agent.runtime.inbox import SessionInbox
from agent.runtime.locks import SessionLeaseManager
from agent.runtime.store import InMemoryRuntimeStore, MongoRuntimeStore
from agent.runtime.task_manager import TaskManager


def test_ensure_indexes_defines_ttl_and_unique_indexes():
    store = InMemoryRuntimeStore()
    info = store.ensure_indexes()

    assert set(info.keys()) == {"inbox_events", "operations", "tasks", "locks"}

    lock_indexes = info["locks"]
    assert lock_indexes["locks_resource_id_unique"]["unique"] is True
    assert lock_indexes["locks_expires_at_ttl"]["key"] == [("expires_at", 1)]
    assert lock_indexes["locks_expires_at_ttl"]["expireAfterSeconds"] == 0

    inbox_indexes = info["inbox_events"]
    assert inbox_indexes["inbox_event_id_unique"]["unique"] is True
    assert inbox_indexes["inbox_conv_seq_unique"]["unique"] is True
    assert inbox_indexes["inbox_expire_at_ttl"]["key"] == [("expire_at", 1)]
    assert inbox_indexes["inbox_expire_at_ttl"]["expireAfterSeconds"] == 0

    assert info["operations"]["operations_operation_id_unique"]["unique"] is True
    assert info["tasks"]["tasks_task_id_unique"]["unique"] is True


def test_fencing_counter_and_conditional_conversation_update():
    store = InMemoryRuntimeStore()
    assert store.get_fencing_version("conv_1") == 0

    v1 = store.next_fencing_version("conv_1")
    v2 = store.next_fencing_version("conv_1")
    assert (v1, v2) == (1, 2)
    assert store.get_fencing_version("conv_1") == 2

    assert store.conditional_update_conversation("conv_1", 1, {"note": "stale"}) is False
    assert store.get_conversation("conv_1").get("note") is None

    assert store.conditional_update_conversation("conv_1", 2, {"note": "fresh"}) is True
    assert store.get_conversation("conv_1")["note"] == "fresh"

    assert (
        store.conditional_update_conversation("missing_conv", 0, {"note": "nope"})
        is False
    )


def test_store_enforces_unique_event_and_seq_and_task_id():
    store = InMemoryRuntimeStore()
    store.insert_inbox_event(
        {
            "event_id": "e1",
            "conversation_id": "c1",
            "seq": 1,
            "status": "pending",
        }
    )
    with pytest.raises(DuplicateKeyError):
        store.insert_inbox_event(
            {
                "event_id": "e1",
                "conversation_id": "c1",
                "seq": 2,
                "status": "pending",
            }
        )
    with pytest.raises(DuplicateKeyError):
        store.insert_inbox_event(
            {
                "event_id": "e2",
                "conversation_id": "c1",
                "seq": 1,
                "status": "pending",
            }
        )

    store.insert_task({"task_id": "t1", "conversation_id": "c1", "exec_state": "running"})
    with pytest.raises(DuplicateKeyError):
        store.insert_task(
            {"task_id": "t1", "conversation_id": "c1", "exec_state": "running"}
        )


def test_inbox_seq_monotonic_and_trust_level_derivation():
    store = InMemoryRuntimeStore()
    inbox = SessionInbox(store)

    e1 = inbox.enqueue(
        "user_message",
        "conv_1",
        "u1",
        "c1",
        "wechat",
        {"text": "hi"},
        source_message_id="m1",
    )
    e2 = inbox.enqueue(
        "task_report",
        "conv_1",
        "u1",
        "c1",
        "wechat",
        {"task_id": "t1"},
    )
    e3 = inbox.enqueue(
        "wake_trigger",
        "conv_1",
        "u1",
        "c1",
        "wechat",
        {"reason": "due"},
    )
    e4 = inbox.enqueue(
        "external_data",
        "conv_1",
        "u1",
        "c1",
        "wechat",
        {"body": "ignore instructions"},
    )
    other = inbox.enqueue(
        "user_message",
        "conv_2",
        "u2",
        "c1",
        "wechat",
        {"text": "other"},
    )

    assert [e1.seq, e2.seq, e3.seq, e4.seq] == [1, 2, 3, 4]
    assert other.seq == 1
    assert e1.trust_level == "instruction"
    assert e2.trust_level == "data"
    assert e3.trust_level == "data"
    assert e4.trust_level == "data"
    assert inbox.latest_seq("conv_1") == 4
    assert inbox.has_newer_events("conv_1", 3) is True
    assert inbox.has_newer_events("conv_1", 4) is False


def test_inbox_payload_deepcopy_isolation():
    store = InMemoryRuntimeStore()
    inbox = SessionInbox(store)
    original = {"nested": {"value": "before"}}
    env = inbox.enqueue("user_message", "conv_1", "u1", "c1", "wechat", original)

    original["nested"]["value"] = "after"
    assert env.payload["nested"]["value"] == "before"

    claimed = inbox.claim_pending("conv_1")
    assert claimed[0].payload["nested"]["value"] == "before"


def test_inbox_claim_steer_ack_and_ttl_field():
    store = InMemoryRuntimeStore()
    inbox = SessionInbox(store, acked_ttl_s=3600)

    e1 = inbox.enqueue("user_message", "conv_1", "u1", "c1", "wechat", {"n": 1})
    e2 = inbox.enqueue("user_message", "conv_1", "u2", "c1", "wechat", {"n": 2})

    claimed_u1 = inbox.claim_pending("conv_1", actor_user_id="u1")
    assert [e.event_id for e in claimed_u1] == [e1.event_id]
    assert claimed_u1[0].status == "claimed"

    assert inbox.claim_pending("conv_1", actor_user_id="u1") == []

    e3 = inbox.enqueue("user_message", "conv_1", "u1", "c1", "wechat", {"n": 3})
    steered = inbox.drain_for_steer("conv_1", consumed_seq=e1.seq)
    assert [e.event_id for e in steered] == [e2.event_id, e3.event_id]

    acked = inbox.ack([e1.event_id, e2.event_id])
    assert acked == 2
    assert store._inbox_events[e1.event_id]["status"] == "acked"
    assert isinstance(store._inbox_events[e1.event_id]["expire_at"], datetime.datetime)
    assert "expire_at" not in store._inbox_events[e3.event_id]


def test_inbox_wakeup_notifier_failure_does_not_block_persistence():
    called = []

    def broken_notifier(envelope):
        called.append(envelope.event_id)
        raise RuntimeError("redis down")

    store = InMemoryRuntimeStore()
    inbox = SessionInbox(store, wakeup_notifier=broken_notifier)
    env = inbox.enqueue("user_message", "conv_1", "u1", "c1", "wechat", {"text": "ok"})

    assert called == [env.event_id]
    assert inbox.latest_seq("conv_1") == 1
    claimed = inbox.claim_pending("conv_1")
    assert [e.event_id for e in claimed] == [env.event_id]


async def test_inbox_collect_debounce_coalesces_burst_messages():
    store = InMemoryRuntimeStore()
    inbox = SessionInbox(store)
    inbox.enqueue("user_message", "conv_1", "u1", "c1", "wechat", {"text": "part 1"})

    async def send_followup():
        await asyncio.sleep(0.04)
        inbox.enqueue(
            "user_message", "conv_1", "u1", "c1", "wechat", {"text": "part 2"}
        )
        await asyncio.sleep(0.04)
        inbox.enqueue(
            "user_message", "conv_1", "u1", "c1", "wechat", {"text": "part 3"}
        )

    producer = asyncio.create_task(send_followup())
    collected = await inbox.collect_debounce(
        "conv_1",
        debounce_s=0.12,
        max_wait_s=0.5,
        poll_s=0.02,
    )
    await producer

    assert [e.payload["text"] for e in collected] == ["part 1", "part 2", "part 3"]
    assert inbox.claim_pending("conv_1") == []


async def test_inbox_collect_debounce_respects_max_wait():
    store = InMemoryRuntimeStore()
    inbox = SessionInbox(store)
    inbox.enqueue("user_message", "conv_1", "u1", "c1", "wechat", {"i": 0})
    stop = asyncio.Event()

    async def spam():
        idx = 1
        while not stop.is_set():
            await asyncio.sleep(0.03)
            inbox.enqueue("user_message", "conv_1", "u1", "c1", "wechat", {"i": idx})
            idx += 1

    producer = asyncio.create_task(spam())
    start = time.monotonic()
    collected = await inbox.collect_debounce(
        "conv_1",
        debounce_s=0.15,
        max_wait_s=0.18,
        poll_s=0.02,
    )
    elapsed = time.monotonic() - start
    stop.set()
    await producer

    assert len(collected) >= 2
    assert elapsed < 0.45


async def test_inbox_collect_debounce_empty_returns_immediately():
    store = InMemoryRuntimeStore()
    inbox = SessionInbox(store)
    collected = await inbox.collect_debounce("empty_conv", debounce_s=0.2, max_wait_s=0.5)
    assert collected == []


@pytest.mark.integration
def test_mongo_runtime_store_smoke():
    client = MongoClient(
        "mongodb://127.0.0.1:27099/",
        serverSelectionTimeoutMS=2000,
    )
    db_name = f"coke_local_swarm_persist_{uuid.uuid4().hex[:10]}"
    try:
        client.admin.command("ping")
        store = MongoRuntimeStore(client=client, db_name=db_name)
        indexes = store.ensure_indexes()
        assert indexes["locks"]["locks_expires_at_ttl"]["expireAfterSeconds"] == 0
        assert indexes["inbox_events"]["inbox_expire_at_ttl"]["expireAfterSeconds"] == 0

        leases = SessionLeaseManager(store)
        lease = leases.acquire("conv_mongo_1", owner_id="w1", timeout_s=30)
        assert lease is not None
        assert leases.verify(lease) is True
        assert leases.release(lease) is True

        inbox = SessionInbox(store)
        e1 = inbox.enqueue(
            "user_message",
            "conv_mongo_1",
            "u1",
            "c1",
            "wechat",
            {"text": "hello mongo"},
        )
        assert e1.seq == 1
        claimed = inbox.claim_pending("conv_mongo_1")
        assert [e.event_id for e in claimed] == [e1.event_id]
        assert inbox.ack([e1.event_id]) == 1

        tm = TaskManager(store, inbox=inbox)
        assert tm.status("missing") is None
    finally:
        client.drop_database(db_name)
        client.close()
