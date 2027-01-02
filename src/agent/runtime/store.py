import copy
import datetime
import threading
import time
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

from bson import ObjectId
from pymongo import ASCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def ensure_utc(value: datetime.datetime) -> datetime.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=datetime.timezone.utc)
    return value.astimezone(datetime.timezone.utc)


def _conversation_doc_id(conversation_id: str) -> Any:
    if isinstance(conversation_id, str) and ObjectId.is_valid(conversation_id):
        return ObjectId(conversation_id)
    return conversation_id


def _strip_mongo_id(doc: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    if doc is None:
        return None
    cleaned = copy.deepcopy(dict(doc))
    cleaned.pop("_id", None)
    return cleaned


class RuntimeStoreProtocol(Protocol):
    def ensure_indexes(self) -> Dict[str, Dict[str, Any]]:
        ...

    def next_fencing_version(self, conversation_id: str) -> int:
        ...

    def get_fencing_version(self, conversation_id: str) -> int:
        ...

    def conditional_update_conversation(
        self,
        conversation_id: str,
        expected_version: int,
        update_fields: Mapping[str, Any],
    ) -> bool:
        ...

    def insert_lock(
        self,
        doc: Mapping[str, Any],
        now: Optional[datetime.datetime] = None,
    ) -> bool:
        ...

    def get_lock(self, resource_id: str) -> Optional[Dict[str, Any]]:
        ...

    def renew_lock(
        self,
        resource_id: str,
        lock_id: str,
        expires_at: datetime.datetime,
        now: Optional[datetime.datetime] = None,
    ) -> bool:
        ...

    def delete_lock(
        self,
        resource_id: str,
        lock_id: Optional[str] = None,
    ) -> bool:
        ...

    def delete_expired_locks(
        self,
        now: Optional[datetime.datetime] = None,
    ) -> int:
        ...

    def next_inbox_seq(self, conversation_id: str) -> int:
        ...

    def latest_inbox_seq(self, conversation_id: str) -> int:
        ...

    def insert_inbox_event(self, doc: Mapping[str, Any]) -> Dict[str, Any]:
        ...

    def list_pending_inbox_events(
        self,
        conversation_id: str,
        actor_user_id: Optional[str] = None,
        after_seq: int = 0,
        up_to_seq: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        ...

    def claim_inbox_events(
        self,
        conversation_id: str,
        actor_user_id: Optional[str] = None,
        up_to_seq: Optional[int] = None,
        after_seq: Optional[int] = None,
        now: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        ...

    def ack_inbox_events(
        self,
        event_ids: Sequence[str],
        acked_at: Optional[datetime.datetime] = None,
        ttl_seconds: Optional[int] = None,
    ) -> int:
        ...

    def expire_inbox_events(
        self,
        event_ids: Sequence[str],
        expired_at: Optional[datetime.datetime] = None,
        ttl_seconds: Optional[int] = None,
    ) -> int:
        ...

    def insert_operation_if_absent(
        self,
        doc: Mapping[str, Any],
    ) -> Tuple[bool, Dict[str, Any]]:
        ...

    def upsert_operation(self, doc: Mapping[str, Any]) -> Dict[str, Any]:
        ...

    def get_operation(self, operation_id: str) -> Optional[Dict[str, Any]]:
        ...

    def update_operation_state(
        self,
        operation_id: str,
        state: str,
        *,
        updated_at: Optional[float] = None,
        result_summary: Optional[Mapping[str, Any]] = None,
        error: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        ...

    def list_operations(
        self,
        *,
        conversation_id: Optional[str] = None,
        states: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        ...

    def insert_task(self, doc: Mapping[str, Any]) -> Dict[str, Any]:
        ...

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        ...

    def update_task(
        self,
        task_id: str,
        updates: Mapping[str, Any],
        *,
        expected_lease_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        ...

    def list_tasks(
        self,
        *,
        conversation_id: Optional[str] = None,
        exec_states: Optional[Sequence[str]] = None,
        logical_turn_key: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        ...


class InMemoryRuntimeStore:
    def __init__(self) -> None:
        self._guard = threading.RLock()
        self._conversations: Dict[str, Dict[str, Any]] = {}
        self._locks: Dict[str, Dict[str, Any]] = {}
        self._inbox_events: Dict[str, Dict[str, Any]] = {}
        self._operations: Dict[str, Dict[str, Any]] = {}
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._indexes: Dict[str, Dict[str, Any]] = {}

    def ensure_indexes(self) -> Dict[str, Dict[str, Any]]:
        with self._guard:
            self._indexes = {
                "inbox_events": {
                    "_id_": {"key": [("_id", 1)]},
                    "inbox_event_id_unique": {
                        "key": [("event_id", 1)],
                        "unique": True,
                    },
                    "inbox_conv_seq_unique": {
                        "key": [("conversation_id", 1), ("seq", 1)],
                        "unique": True,
                    },
                    "inbox_conv_status_seq": {
                        "key": [
                            ("conversation_id", 1),
                            ("status", 1),
                            ("seq", 1),
                        ],
                    },
                    "inbox_expire_at_ttl": {
                        "key": [("expire_at", 1)],
                        "expireAfterSeconds": 0,
                    },
                },
                "operations": {
                    "_id_": {"key": [("_id", 1)]},
                    "operations_operation_id_unique": {
                        "key": [("operation_id", 1)],
                        "unique": True,
                    },
                    "operations_conv_state_updated": {
                        "key": [
                            ("conversation_id", 1),
                            ("state", 1),
                            ("updated_at", 1),
                        ],
                    },
                },
                "tasks": {
                    "_id_": {"key": [("_id", 1)]},
                    "tasks_task_id_unique": {
                        "key": [("task_id", 1)],
                        "unique": True,
                    },
                    "tasks_conv_state_updated": {
                        "key": [
                            ("conversation_id", 1),
                            ("exec_state", 1),
                            ("updated_at", 1),
                        ],
                    },
                    "tasks_turn_state": {
                        "key": [("logical_turn_key", 1), ("exec_state", 1)],
                    },
                },
                "locks": {
                    "_id_": {"key": [("_id", 1)]},
                    "locks_resource_id_unique": {
                        "key": [("resource_id", 1)],
                        "unique": True,
                    },
                    "locks_expires_at_ttl": {
                        "key": [("expires_at", 1)],
                        "expireAfterSeconds": 0,
                    },
                },
            }
            return copy.deepcopy(self._indexes)

    def next_fencing_version(self, conversation_id: str) -> int:
        with self._guard:
            conv = self._conversations.setdefault(
                conversation_id,
                {"_id": conversation_id, "fencing_version": 0, "inbox_seq": 0},
            )
            conv["fencing_version"] = int(conv.get("fencing_version", 0)) + 1
            return conv["fencing_version"]

    def get_fencing_version(self, conversation_id: str) -> int:
        with self._guard:
            conv = self._conversations.get(conversation_id)
            if not conv:
                return 0
            return int(conv.get("fencing_version", 0))

    def conditional_update_conversation(
        self,
        conversation_id: str,
        expected_version: int,
        update_fields: Mapping[str, Any],
    ) -> bool:
        with self._guard:
            conv = self._conversations.get(conversation_id)
            if not conv:
                return False
            if int(conv.get("fencing_version", 0)) != expected_version:
                return False
            for key, value in update_fields.items():
                conv[key] = copy.deepcopy(value)
            return True

    def get_conversation(self, conversation_id: str) -> Optional[Dict[str, Any]]:
        with self._guard:
            conv = self._conversations.get(conversation_id)
            return copy.deepcopy(conv) if conv is not None else None

    def insert_lock(
        self,
        doc: Mapping[str, Any],
        now: Optional[datetime.datetime] = None,
    ) -> bool:
        current = ensure_utc(now) if now is not None else utc_now()
        resource_id = str(doc["resource_id"])
        with self._guard:
            existing = self._locks.get(resource_id)
            if existing is not None:
                if ensure_utc(existing["expires_at"]) > current:
                    return False
                del self._locks[resource_id]
            stored = copy.deepcopy(dict(doc))
            stored["expires_at"] = ensure_utc(stored["expires_at"])
            if "created_at" in stored and isinstance(
                stored["created_at"], datetime.datetime
            ):
                stored["created_at"] = ensure_utc(stored["created_at"])
            self._locks[resource_id] = stored
            return True

    def get_lock(self, resource_id: str) -> Optional[Dict[str, Any]]:
        with self._guard:
            doc = self._locks.get(resource_id)
            return copy.deepcopy(doc) if doc is not None else None

    def renew_lock(
        self,
        resource_id: str,
        lock_id: str,
        expires_at: datetime.datetime,
        now: Optional[datetime.datetime] = None,
    ) -> bool:
        current = ensure_utc(now) if now is not None else utc_now()
        with self._guard:
            doc = self._locks.get(resource_id)
            if doc is None:
                return False
            if doc.get("lock_id") != lock_id:
                return False
            if ensure_utc(doc["expires_at"]) <= current:
                return False
            doc["expires_at"] = ensure_utc(expires_at)
            return True

    def delete_lock(
        self,
        resource_id: str,
        lock_id: Optional[str] = None,
    ) -> bool:
        with self._guard:
            doc = self._locks.get(resource_id)
            if doc is None:
                return False
            if lock_id is not None and doc.get("lock_id") != lock_id:
                return False
            del self._locks[resource_id]
            return True

    def delete_expired_locks(
        self,
        now: Optional[datetime.datetime] = None,
    ) -> int:
        current = ensure_utc(now) if now is not None else utc_now()
        with self._guard:
            expired_keys = [
                key
                for key, doc in self._locks.items()
                if ensure_utc(doc["expires_at"]) <= current
            ]
            for key in expired_keys:
                del self._locks[key]
            return len(expired_keys)

    def next_inbox_seq(self, conversation_id: str) -> int:
        with self._guard:
            conv = self._conversations.setdefault(
                conversation_id,
                {"_id": conversation_id, "fencing_version": 0, "inbox_seq": 0},
            )
            conv["inbox_seq"] = int(conv.get("inbox_seq", 0)) + 1
            return conv["inbox_seq"]

    def latest_inbox_seq(self, conversation_id: str) -> int:
        with self._guard:
            conv = self._conversations.get(conversation_id)
            if not conv:
                return 0
            return int(conv.get("inbox_seq", 0))

    def insert_inbox_event(self, doc: Mapping[str, Any]) -> Dict[str, Any]:
        stored = copy.deepcopy(dict(doc))
        event_id = str(stored["event_id"])
        conversation_id = str(stored["conversation_id"])
        seq = int(stored["seq"])
        with self._guard:
            if event_id in self._inbox_events:
                raise DuplicateKeyError(f"duplicate event_id: {event_id}")
            for existing in self._inbox_events.values():
                if (
                    existing["conversation_id"] == conversation_id
                    and int(existing["seq"]) == seq
                ):
                    raise DuplicateKeyError(
                        f"duplicate conversation_id/seq: {conversation_id}/{seq}"
                    )
            self._inbox_events[event_id] = stored
            return copy.deepcopy(stored)

    def list_pending_inbox_events(
        self,
        conversation_id: str,
        actor_user_id: Optional[str] = None,
        after_seq: int = 0,
        up_to_seq: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        with self._guard:
            matches = []
            for doc in self._inbox_events.values():
                if doc["conversation_id"] != conversation_id:
                    continue
                if doc.get("status") != "pending":
                    continue
                seq = int(doc["seq"])
                if seq <= after_seq:
                    continue
                if up_to_seq is not None and seq > up_to_seq:
                    continue
                if actor_user_id is not None and doc.get("actor_user_id") != actor_user_id:
                    continue
                matches.append(copy.deepcopy(doc))
            matches.sort(key=lambda item: int(item["seq"]))
            return matches

    def claim_inbox_events(
        self,
        conversation_id: str,
        actor_user_id: Optional[str] = None,
        up_to_seq: Optional[int] = None,
        after_seq: Optional[int] = None,
        now: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        claimed_at = float(now) if now is not None else time.time()
        lower_bound = after_seq if after_seq is not None else -1
        with self._guard:
            candidates = []
            for doc in self._inbox_events.values():
                if doc["conversation_id"] != conversation_id:
                    continue
                if doc.get("status") != "pending":
                    continue
                seq = int(doc["seq"])
                if seq <= lower_bound:
                    continue
                if up_to_seq is not None and seq > up_to_seq:
                    continue
                if actor_user_id is not None and doc.get("actor_user_id") != actor_user_id:
                    continue
                candidates.append(doc)
            candidates.sort(key=lambda item: int(item["seq"]))
            claimed: List[Dict[str, Any]] = []
            for doc in candidates:
                doc["status"] = "claimed"
                doc["claimed_at"] = claimed_at
                claimed.append(copy.deepcopy(doc))
            return claimed

    def ack_inbox_events(
        self,
        event_ids: Sequence[str],
        acked_at: Optional[datetime.datetime] = None,
        ttl_seconds: Optional[int] = None,
    ) -> int:
        ts = ensure_utc(acked_at) if acked_at is not None else utc_now()
        expire_at = (
            ts + datetime.timedelta(seconds=ttl_seconds)
            if ttl_seconds is not None
            else None
        )
        updated = 0
        with self._guard:
            for event_id in event_ids:
                doc = self._inbox_events.get(event_id)
                if doc is None:
                    continue
                doc["status"] = "acked"
                doc["acked_at"] = ts
                if expire_at is not None:
                    doc["expire_at"] = expire_at
                updated += 1
        return updated

    def expire_inbox_events(
        self,
        event_ids: Sequence[str],
        expired_at: Optional[datetime.datetime] = None,
        ttl_seconds: Optional[int] = None,
    ) -> int:
        ts = ensure_utc(expired_at) if expired_at is not None else utc_now()
        expire_at = (
            ts + datetime.timedelta(seconds=ttl_seconds)
            if ttl_seconds is not None
            else None
        )
        updated = 0
        with self._guard:
            for event_id in event_ids:
                doc = self._inbox_events.get(event_id)
                if doc is None:
                    continue
                doc["status"] = "expired"
                doc["expired_at"] = ts
                if expire_at is not None:
                    doc["expire_at"] = expire_at
                updated += 1
        return updated

    def insert_operation_if_absent(
        self,
        doc: Mapping[str, Any],
    ) -> Tuple[bool, Dict[str, Any]]:
        operation_id = str(doc["operation_id"])
        with self._guard:
            existing = self._operations.get(operation_id)
            if existing is not None:
                return False, copy.deepcopy(existing)
            stored = copy.deepcopy(dict(doc))
            self._operations[operation_id] = stored
            return True, copy.deepcopy(stored)

    def upsert_operation(self, doc: Mapping[str, Any]) -> Dict[str, Any]:
        operation_id = str(doc["operation_id"])
        stored = copy.deepcopy(dict(doc))
        with self._guard:
            self._operations[operation_id] = stored
            return copy.deepcopy(stored)

    def get_operation(self, operation_id: str) -> Optional[Dict[str, Any]]:
        with self._guard:
            doc = self._operations.get(operation_id)
            return copy.deepcopy(doc) if doc is not None else None

    def update_operation_state(
        self,
        operation_id: str,
        state: str,
        *,
        updated_at: Optional[float] = None,
        result_summary: Optional[Mapping[str, Any]] = None,
        error: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        ts = float(updated_at) if updated_at is not None else time.time()
        with self._guard:
            doc = self._operations.get(operation_id)
            if doc is None:
                return None
            doc["state"] = state
            doc["updated_at"] = ts
            if result_summary is not None:
                doc["result_summary"] = copy.deepcopy(dict(result_summary))
            if error is not None:
                doc["error"] = error
            if task_id is not None:
                doc["task_id"] = task_id
            return copy.deepcopy(doc)

    def list_operations(
        self,
        *,
        conversation_id: Optional[str] = None,
        states: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        state_set = set(states) if states is not None else None
        with self._guard:
            results = []
            for doc in self._operations.values():
                if conversation_id is not None and doc.get("conversation_id") != conversation_id:
                    continue
                if state_set is not None and doc.get("state") not in state_set:
                    continue
                results.append(copy.deepcopy(doc))
            results.sort(key=lambda item: float(item.get("updated_at", 0.0)))
            return results

    def insert_task(self, doc: Mapping[str, Any]) -> Dict[str, Any]:
        task_id = str(doc["task_id"])
        stored = copy.deepcopy(dict(doc))
        with self._guard:
            if task_id in self._tasks:
                raise DuplicateKeyError(f"duplicate task_id: {task_id}")
            self._tasks[task_id] = stored
            return copy.deepcopy(stored)

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        with self._guard:
            doc = self._tasks.get(task_id)
            return copy.deepcopy(doc) if doc is not None else None

    def update_task(
        self,
        task_id: str,
        updates: Mapping[str, Any],
        *,
        expected_lease_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._guard:
            doc = self._tasks.get(task_id)
            if doc is None:
                return None
            if (
                expected_lease_id is not None
                and doc.get("lease_id") != expected_lease_id
            ):
                return None
            for key, value in updates.items():
                doc[key] = copy.deepcopy(value)
            return copy.deepcopy(doc)

    def list_tasks(
        self,
        *,
        conversation_id: Optional[str] = None,
        exec_states: Optional[Sequence[str]] = None,
        logical_turn_key: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        state_set = set(exec_states) if exec_states is not None else None
        with self._guard:
            results = []
            for doc in self._tasks.values():
                if conversation_id is not None and doc.get("conversation_id") != conversation_id:
                    continue
                if state_set is not None and doc.get("exec_state") not in state_set:
                    continue
                if logical_turn_key is not None and doc.get("logical_turn_key") != logical_turn_key:
                    continue
                results.append(copy.deepcopy(doc))
            results.sort(key=lambda item: float(item.get("created_at", 0.0)))
            return results


class MongoRuntimeStore:
    def __init__(
        self,
        db: Any = None,
        *,
        client: Any = None,
        db_name: Optional[str] = None,
        locks_collection: str = "locks",
        conversations_collection: str = "conversations",
        inbox_collection: str = "inbox_events",
        operations_collection: str = "operations",
        tasks_collection: str = "tasks",
    ) -> None:
        if db is None:
            if client is None or not db_name:
                raise ValueError(
                    "Either db or both client and db_name must be provided"
                )
            db = client[db_name]
        self.db = db
        self.locks = self.db[locks_collection]
        self.conversations = self.db[conversations_collection]
        self.inbox_events = self.db[inbox_collection]
        self.operations = self.db[operations_collection]
        self.tasks = self.db[tasks_collection]

    def ensure_indexes(self) -> Dict[str, Dict[str, Any]]:
        self.inbox_events.create_index(
            [("event_id", ASCENDING)],
            name="inbox_event_id_unique",
            unique=True,
        )
        self.inbox_events.create_index(
            [("conversation_id", ASCENDING), ("seq", ASCENDING)],
            name="inbox_conv_seq_unique",
            unique=True,
        )
        self.inbox_events.create_index(
            [
                ("conversation_id", ASCENDING),
                ("status", ASCENDING),
                ("seq", ASCENDING),
            ],
            name="inbox_conv_status_seq",
        )
        self.inbox_events.create_index(
            [("expire_at", ASCENDING)],
            name="inbox_expire_at_ttl",
            expireAfterSeconds=0,
        )

        self.operations.create_index(
            [("operation_id", ASCENDING)],
            name="operations_operation_id_unique",
            unique=True,
        )
        self.operations.create_index(
            [
                ("conversation_id", ASCENDING),
                ("state", ASCENDING),
                ("updated_at", ASCENDING),
            ],
            name="operations_conv_state_updated",
        )

        self.tasks.create_index(
            [("task_id", ASCENDING)],
            name="tasks_task_id_unique",
            unique=True,
        )
        self.tasks.create_index(
            [
                ("conversation_id", ASCENDING),
                ("exec_state", ASCENDING),
                ("updated_at", ASCENDING),
            ],
            name="tasks_conv_state_updated",
        )
        self.tasks.create_index(
            [("logical_turn_key", ASCENDING), ("exec_state", ASCENDING)],
            name="tasks_turn_state",
        )

        self.locks.create_index(
            [("resource_id", ASCENDING)],
            unique=True,
        )
        self.locks.create_index(
            [("expires_at", ASCENDING)],
            name="locks_expires_at_ttl",
            expireAfterSeconds=0,
        )

        return {
            "inbox_events": self.inbox_events.index_information(),
            "operations": self.operations.index_information(),
            "tasks": self.tasks.index_information(),
            "locks": self.locks.index_information(),
        }

    def next_fencing_version(self, conversation_id: str) -> int:
        doc = self.conversations.find_one_and_update(
            {"_id": _conversation_doc_id(conversation_id)},
            {"$inc": {"fencing_version": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return int(doc["fencing_version"])

    def get_fencing_version(self, conversation_id: str) -> int:
        doc = self.conversations.find_one(
            {"_id": _conversation_doc_id(conversation_id)},
            {"fencing_version": 1},
        )
        if not doc:
            return 0
        return int(doc.get("fencing_version", 0))

    def conditional_update_conversation(
        self,
        conversation_id: str,
        expected_version: int,
        update_fields: Mapping[str, Any],
    ) -> bool:
        result = self.conversations.update_one(
            {
                "_id": _conversation_doc_id(conversation_id),
                "fencing_version": expected_version,
            },
            {"$set": copy.deepcopy(dict(update_fields))},
        )
        return result.matched_count > 0

    def insert_lock(
        self,
        doc: Mapping[str, Any],
        now: Optional[datetime.datetime] = None,
    ) -> bool:
        current = ensure_utc(now) if now is not None else utc_now()
        resource_id = str(doc["resource_id"])
        self.locks.delete_one(
            {"resource_id": resource_id, "expires_at": {"$lte": current}}
        )
        stored = copy.deepcopy(dict(doc))
        stored["expires_at"] = ensure_utc(stored["expires_at"])
        if "created_at" in stored and isinstance(
            stored["created_at"], datetime.datetime
        ):
            stored["created_at"] = ensure_utc(stored["created_at"])
        try:
            result = self.locks.insert_one(stored)
            return bool(result.acknowledged)
        except DuplicateKeyError:
            return False

    def get_lock(self, resource_id: str) -> Optional[Dict[str, Any]]:
        doc = self.locks.find_one({"resource_id": resource_id})
        cleaned = _strip_mongo_id(doc)
        if cleaned is not None and isinstance(
            cleaned.get("expires_at"), datetime.datetime
        ):
            cleaned["expires_at"] = ensure_utc(cleaned["expires_at"])
        return cleaned

    def renew_lock(
        self,
        resource_id: str,
        lock_id: str,
        expires_at: datetime.datetime,
        now: Optional[datetime.datetime] = None,
    ) -> bool:
        current = ensure_utc(now) if now is not None else utc_now()
        result = self.locks.update_one(
            {
                "resource_id": resource_id,
                "lock_id": lock_id,
                "expires_at": {"$gt": current},
            },
            {"$set": {"expires_at": ensure_utc(expires_at)}},
        )
        return result.matched_count > 0

    def delete_lock(
        self,
        resource_id: str,
        lock_id: Optional[str] = None,
    ) -> bool:
        query: Dict[str, Any] = {"resource_id": resource_id}
        if lock_id is not None:
            query["lock_id"] = lock_id
        result = self.locks.delete_one(query)
        return result.deleted_count > 0

    def delete_expired_locks(
        self,
        now: Optional[datetime.datetime] = None,
    ) -> int:
        current = ensure_utc(now) if now is not None else utc_now()
        result = self.locks.delete_many({"expires_at": {"$lte": current}})
        return int(result.deleted_count)

    def next_inbox_seq(self, conversation_id: str) -> int:
        doc = self.conversations.find_one_and_update(
            {"_id": _conversation_doc_id(conversation_id)},
            {"$inc": {"inbox_seq": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return int(doc["inbox_seq"])

    def latest_inbox_seq(self, conversation_id: str) -> int:
        doc = self.conversations.find_one(
            {"_id": _conversation_doc_id(conversation_id)},
            {"inbox_seq": 1},
        )
        if not doc:
            return 0
        return int(doc.get("inbox_seq", 0))

    def insert_inbox_event(self, doc: Mapping[str, Any]) -> Dict[str, Any]:
        stored = copy.deepcopy(dict(doc))
        self.inbox_events.insert_one(stored)
        return _strip_mongo_id(stored) or {}

    def list_pending_inbox_events(
        self,
        conversation_id: str,
        actor_user_id: Optional[str] = None,
        after_seq: int = 0,
        up_to_seq: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        query: Dict[str, Any] = {
            "conversation_id": conversation_id,
            "status": "pending",
        }
        seq_filter: Dict[str, Any] = {"$gt": after_seq}
        if up_to_seq is not None:
            seq_filter["$lte"] = up_to_seq
        query["seq"] = seq_filter
        if actor_user_id is not None:
            query["actor_user_id"] = actor_user_id
        cursor = self.inbox_events.find(query).sort("seq", ASCENDING)
        return [_strip_mongo_id(doc) for doc in cursor if doc is not None]

    def claim_inbox_events(
        self,
        conversation_id: str,
        actor_user_id: Optional[str] = None,
        up_to_seq: Optional[int] = None,
        after_seq: Optional[int] = None,
        now: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        claimed_at = float(now) if now is not None else time.time()
        query: Dict[str, Any] = {
            "conversation_id": conversation_id,
            "status": "pending",
        }
        seq_filter: Dict[str, Any] = {}
        if after_seq is not None:
            seq_filter["$gt"] = after_seq
        if up_to_seq is not None:
            seq_filter["$lte"] = up_to_seq
        if seq_filter:
            query["seq"] = seq_filter
        if actor_user_id is not None:
            query["actor_user_id"] = actor_user_id
        candidates = list(
            self.inbox_events.find(query, {"event_id": 1}).sort("seq", ASCENDING)
        )
        claimed: List[Dict[str, Any]] = []
        for item in candidates:
            updated = self.inbox_events.find_one_and_update(
                {"event_id": item["event_id"], "status": "pending"},
                {"$set": {"status": "claimed", "claimed_at": claimed_at}},
                return_document=ReturnDocument.AFTER,
            )
            cleaned = _strip_mongo_id(updated)
            if cleaned is not None:
                claimed.append(cleaned)
        return claimed

    def ack_inbox_events(
        self,
        event_ids: Sequence[str],
        acked_at: Optional[datetime.datetime] = None,
        ttl_seconds: Optional[int] = None,
    ) -> int:
        if not event_ids:
            return 0
        ts = ensure_utc(acked_at) if acked_at is not None else utc_now()
        updates: Dict[str, Any] = {"status": "acked", "acked_at": ts}
        if ttl_seconds is not None:
            updates["expire_at"] = ts + datetime.timedelta(seconds=ttl_seconds)
        result = self.inbox_events.update_many(
            {"event_id": {"$in": list(event_ids)}},
            {"$set": updates},
        )
        return int(result.matched_count)

    def expire_inbox_events(
        self,
        event_ids: Sequence[str],
        expired_at: Optional[datetime.datetime] = None,
        ttl_seconds: Optional[int] = None,
    ) -> int:
        if not event_ids:
            return 0
        ts = ensure_utc(expired_at) if expired_at is not None else utc_now()
        updates: Dict[str, Any] = {"status": "expired", "expired_at": ts}
        if ttl_seconds is not None:
            updates["expire_at"] = ts + datetime.timedelta(seconds=ttl_seconds)
        result = self.inbox_events.update_many(
            {"event_id": {"$in": list(event_ids)}},
            {"$set": updates},
        )
        return int(result.matched_count)

    def insert_operation_if_absent(
        self,
        doc: Mapping[str, Any],
    ) -> Tuple[bool, Dict[str, Any]]:
        stored = copy.deepcopy(dict(doc))
        operation_id = str(stored["operation_id"])
        try:
            self.operations.insert_one(stored)
            return True, _strip_mongo_id(stored) or {}
        except DuplicateKeyError:
            existing = self.get_operation(operation_id)
            return False, existing or {}

    def upsert_operation(self, doc: Mapping[str, Any]) -> Dict[str, Any]:
        stored = copy.deepcopy(dict(doc))
        operation_id = str(stored["operation_id"])
        self.operations.replace_one(
            {"operation_id": operation_id},
            stored,
            upsert=True,
        )
        return _strip_mongo_id(stored) or {}

    def get_operation(self, operation_id: str) -> Optional[Dict[str, Any]]:
        doc = self.operations.find_one({"operation_id": operation_id})
        return _strip_mongo_id(doc)

    def update_operation_state(
        self,
        operation_id: str,
        state: str,
        *,
        updated_at: Optional[float] = None,
        result_summary: Optional[Mapping[str, Any]] = None,
        error: Optional[str] = None,
        task_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        ts = float(updated_at) if updated_at is not None else time.time()
        updates: Dict[str, Any] = {"state": state, "updated_at": ts}
        if result_summary is not None:
            updates["result_summary"] = copy.deepcopy(dict(result_summary))
        if error is not None:
            updates["error"] = error
        if task_id is not None:
            updates["task_id"] = task_id
        doc = self.operations.find_one_and_update(
            {"operation_id": operation_id},
            {"$set": updates},
            return_document=ReturnDocument.AFTER,
        )
        return _strip_mongo_id(doc)

    def list_operations(
        self,
        *,
        conversation_id: Optional[str] = None,
        states: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        query: Dict[str, Any] = {}
        if conversation_id is not None:
            query["conversation_id"] = conversation_id
        if states is not None:
            query["state"] = {"$in": list(states)}
        cursor = self.operations.find(query).sort("updated_at", ASCENDING)
        return [_strip_mongo_id(doc) for doc in cursor if doc is not None]

    def insert_task(self, doc: Mapping[str, Any]) -> Dict[str, Any]:
        stored = copy.deepcopy(dict(doc))
        self.tasks.insert_one(stored)
        return _strip_mongo_id(stored) or {}

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        doc = self.tasks.find_one({"task_id": task_id})
        return _strip_mongo_id(doc)

    def update_task(
        self,
        task_id: str,
        updates: Mapping[str, Any],
        *,
        expected_lease_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        query: Dict[str, Any] = {"task_id": task_id}
        if expected_lease_id is not None:
            query["lease_id"] = expected_lease_id
        doc = self.tasks.find_one_and_update(
            query,
            {"$set": copy.deepcopy(dict(updates))},
            return_document=ReturnDocument.AFTER,
        )
        return _strip_mongo_id(doc)

    def list_tasks(
        self,
        *,
        conversation_id: Optional[str] = None,
        exec_states: Optional[Sequence[str]] = None,
        logical_turn_key: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        query: Dict[str, Any] = {}
        if conversation_id is not None:
            query["conversation_id"] = conversation_id
        if exec_states is not None:
            query["exec_state"] = {"$in": list(exec_states)}
        if logical_turn_key is not None:
            query["logical_turn_key"] = logical_turn_key
        cursor = self.tasks.find(query).sort("created_at", ASCENDING)
        return [_strip_mongo_id(doc) for doc in cursor if doc is not None]
