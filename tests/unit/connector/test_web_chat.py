from types import SimpleNamespace

import pytest
from bson import ObjectId

from connector.web_chat.app import create_app, validate_bind_host
from connector.web_chat.service import WebChatService
from connector.web_chat.snapshot_cloner import (
    clone_user_from_snapshot,
    list_snapshot_users,
)


class FakeCursor(list):
    def sort(self, key, direction):
        reverse = direction == -1
        return FakeCursor(sorted(self, key=lambda doc: doc.get(key) or 0, reverse=reverse))

    def limit(self, n):
        return FakeCursor(self[:n])


class FakeCollection:
    def __init__(self, docs=None, *, fail_find=False):
        self.docs = list(docs or [])
        self.fail_find = fail_find

    def find(self, query=None, projection=None):
        if self.fail_find:
            raise RuntimeError("collection unavailable")
        matched = [doc for doc in self.docs if _matches(doc, query or {})]
        if projection is not None:
            projected = []
            for doc in matched:
                item = {"_id": doc["_id"]} if "_id" in doc else {}
                for key, included in projection.items():
                    if included and key in doc:
                        item[key] = doc[key]
                projected.append(item)
            return FakeCursor(projected)
        return FakeCursor(matched)

    def insert_one(self, doc):
        stored = dict(doc)
        if "_id" not in stored:
            stored["_id"] = ObjectId()
        self.docs.append(stored)
        return SimpleNamespace(inserted_id=stored["_id"])

    def update_one(self, query, update):
        for doc in self.docs:
            if _matches(doc, query):
                for key, value in update.get("$set", {}).items():
                    doc[key] = value
                return SimpleNamespace(modified_count=1)
        return SimpleNamespace(modified_count=0)


    def find_one(self, query=None, projection=None, sort=None):
        cursor = self.find(query, projection=projection)
        if sort:
            for key, direction in reversed(sort):
                cursor = cursor.sort(key, direction)
        return cursor[0] if cursor else None

    def replace_one(self, query, doc, upsert=False):
        for idx, existing in enumerate(self.docs):
            if _matches(existing, query):
                self.docs[idx] = dict(doc)
                return SimpleNamespace(modified_count=1, upserted_id=None)
        if upsert:
            stored = dict(doc)
            if "_id" not in stored:
                stored["_id"] = ObjectId()
            self.docs.append(stored)
            return SimpleNamespace(modified_count=0, upserted_id=stored["_id"])
        return SimpleNamespace(modified_count=0, upserted_id=None)

    def aggregate(self, pipeline):
        docs = list(self.docs)
        for stage in pipeline:
            if "$group" in stage:
                spec = stage["$group"]
                id_expr = spec["_id"]
                buckets = {}
                for doc in docs:
                    if isinstance(id_expr, str) and id_expr.startswith("$"):
                        key = _get_nested(doc, id_expr[1:])
                        bucket_key = key
                    elif isinstance(id_expr, dict):
                        key = {
                            k: _get_nested(doc, v[1:]) if isinstance(v, str) and v.startswith("$") else v
                            for k, v in id_expr.items()
                        }
                        bucket_key = tuple(sorted(key.items()))
                    else:
                        key = id_expr
                        bucket_key = key
                    row = buckets.setdefault(bucket_key, {"_id": key})
                    for field, acc in spec.items():
                        if field == "_id":
                            continue
                        if "$sum" in acc:
                            row[field] = row.get(field, 0) + int(acc["$sum"])
                        elif "$max" in acc:
                            field_name = acc["$max"][1:]
                            val = _get_nested(doc, field_name) or 0
                            row[field] = max(row.get(field, 0), val)
                docs = list(buckets.values())
        return docs


def _get_nested(doc, path):
    parts = path.split(".")
    cur = doc
    for idx, part in enumerate(parts):
        if isinstance(cur, list):
            rest = ".".join(parts[idx:])
            return [_get_nested(item, rest) for item in cur if isinstance(item, dict)]
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


class FakeDB:
    def __init__(self, name="coke_local_test", **collections):
        self.name = name
        self._collections = {
            "users": FakeCollection(),
            "relations": FakeCollection(),
            "conversations": FakeCollection(),
            "inputmessages": FakeCollection(),
            "outputmessages": FakeCollection(),
            "reminders": FakeCollection(),
            "reminders_archive": FakeCollection(),
            "embeddings": FakeCollection(),
            "notes": FakeCollection(),
            "model_confusion_events": FakeCollection(),
            "usage_records": FakeCollection(),
            "browser_intents": FakeCollection(),
        }
        self._collections.update(collections)

    def __getitem__(self, name):
        return self._collections[name]


def _matches(doc, query):
    for key, value in query.items():
        if key == "$or":
            if not any(_matches(doc, clause) for clause in value):
                return False
            continue
        actual = _get_nested(doc, key)
        if isinstance(value, dict):
            for op, expected in value.items():
                if op == "$ne" and actual == expected:
                    return False
                if op == "$lte" and (actual is None or actual > expected):
                    return False
                if op == "$gt" and (actual is None or actual <= expected):
                    return False
                if op == "$in":
                    if isinstance(actual, list):
                        if not any(item in expected for item in actual):
                            return False
                    elif actual not in expected:
                        return False
                if op == "$exists":
                    exists = _nested_exists(doc, key)
                    if exists != expected:
                        return False
        elif isinstance(actual, list):
            if value not in actual:
                return False
        elif actual != value:
            return False
    return True


def _nested_exists(doc, path):
    cur = doc
    parts = path.split(".")
    for part in parts:
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return True


def _seed_db(*, db_name="coke_local_test", reminders_fail=False):
    user_id = str(ObjectId())
    char_id = str(ObjectId())
    db = FakeDB(
        name=db_name,
        users=FakeCollection(
            [
                {
                    "_id": ObjectId(user_id),
                    "name": "test_user",
                    "is_character": False,
                    "status": "active",
                    "platforms": {"wechat": {"id": "wxid_test_user", "nickname": "测试用户"}},
                },
                {
                    "_id": ObjectId(char_id),
                    "name": "coke",
                    "is_character": True,
                    "status": "active",
                    "platforms": {"wechat": {"id": "wxid_coke", "nickname": "Coke"}},
                },
            ]
        ),
        reminders=FakeCollection(fail_find=reminders_fail),
    )
    return db, user_id, char_id


def test_send_message_writes_inputmessages_and_publishes_redis_stream():
    db, user_id, char_id = _seed_db()
    stream_events = []

    class FakeRedis:
        def xadd(self, stream_key, payload):
            stream_events.append((stream_key, payload))

    service = WebChatService(
        db,
        redis_client=FakeRedis(),
        redis_stream_key="coke:input",
        queue_mode="redis",
        default_user_id=user_id,
        default_character_id=char_id,
    )

    created = service.send_message(user_id, char_id, "提醒我5分钟后喝水", now_ts=1000)

    assert created["side"] == "user"
    assert created["status"] == "pending"
    assert created["text"] == "提醒我5分钟后喝水"
    stored = db["inputmessages"].docs[0]
    assert stored["from_user"] == user_id
    assert stored["to_user"] == char_id
    assert stored["platform"] == "wechat"
    assert stored["chatroom_name"] is None
    assert stored["status"] == "pending"
    assert stored["metadata"] == {"source": "web_chat"}
    assert len(stream_events) == 1
    assert stream_events[0][0] == "coke:input"
    assert stream_events[0][1]["message_id"] == created["id"]


def test_get_timeline_delivers_due_outputs_and_keeps_future_pending():
    db, user_id, char_id = _seed_db()
    db["inputmessages"].insert_one(
        {
            "from_user": user_id,
            "to_user": char_id,
            "platform": "wechat",
            "chatroom_name": None,
            "message_type": "text",
            "message": "你好",
            "status": "handled",
            "input_timestamp": 100,
        }
    )
    due_id = db["outputmessages"].insert_one(
        {
            "from_user": char_id,
            "to_user": user_id,
            "platform": "wechat",
            "chatroom_name": None,
            "message_type": "text",
            "message": "到点了，喝水吧",
            "source": "reminder",
            "status": "pending",
            "expect_output_timestamp": 110,
        }
    ).inserted_id
    future_id = db["outputmessages"].insert_one(
        {
            "from_user": char_id,
            "to_user": user_id,
            "platform": "wechat",
            "chatroom_name": None,
            "message_type": "text",
            "message": "一会儿提醒你",
            "source": "proactive_message",
            "status": "pending",
            "expect_output_timestamp": 200,
        }
    ).inserted_id

    service = WebChatService(db, default_user_id=user_id, default_character_id=char_id)
    timeline = service.get_timeline(user_id, char_id, deliver_due=True, now_ts=120)

    assert timeline["delivered_ids"] == [str(due_id)]
    assert timeline["future_outputs"] == 1
    assert timeline["is_typing"] is False
    assert [m["text"] for m in timeline["messages"]] == [
        "你好",
        "到点了，喝水吧",
        "一会儿提醒你",
    ]
    assert timeline["messages"][1]["source"] == "reminder"
    assert timeline["messages"][1]["is_future"] is False
    assert timeline["messages"][2]["is_future"] is True

    by_id = {str(doc["_id"]): doc for doc in db["outputmessages"].docs}
    assert by_id[str(due_id)]["status"] == "handled"
    assert by_id[str(due_id)]["handled_timestamp"] == 120
    assert by_id[str(future_id)]["status"] == "pending"


def test_get_timeline_readonly_does_not_mark_due_outputs_handled():
    db, user_id, char_id = _seed_db()
    due_id = db["outputmessages"].insert_one(
        {
            "from_user": char_id,
            "to_user": user_id,
            "platform": "wechat",
            "chatroom_name": None,
            "message_type": "text",
            "message": "保持 pending",
            "status": "pending",
            "expect_output_timestamp": 50,
        }
    ).inserted_id

    service = WebChatService(db)
    timeline = service.get_timeline(
        user_id, char_id, deliver_due=False, include_future=False, now_ts=100
    )

    assert timeline["delivered_ids"] == []
    assert db["outputmessages"].docs[0]["_id"] == due_id
    assert db["outputmessages"].docs[0]["status"] == "pending"


def test_reminders_three_state_distinguishes_empty_and_unavailable():
    empty_db, user_id, char_id = _seed_db(reminders_fail=False)
    empty_service = WebChatService(empty_db)
    assert (
        empty_service.get_timeline(user_id, char_id, now_ts=100)["reminders_state"]
        == "empty"
    )

    broken_db, user_id2, char_id2 = _seed_db(reminders_fail=True)
    broken_service = WebChatService(broken_db)
    broken_res = broken_service.get_timeline(user_id2, char_id2, now_ts=100)
    assert broken_res["reminders_state"] == "unavailable"
    assert broken_res["reminders"] == []


def test_flask_endpoints_and_validation():
    db, user_id, char_id = _seed_db(db_name="mymongo")
    service = WebChatService(
        db,
        db_name="mymongo",
        mongo_host="127.0.0.1:27017",
        default_user_id=user_id,
        default_character_id=char_id,
    )
    app = create_app(service=service)
    client = app.test_client()

    page = client.get("/")
    assert page.status_code == 200
    assert "微信模拟对话".encode("utf-8") in page.data

    meta = client.get("/api/meta").get_json()
    assert meta["is_production_db"] is True
    assert meta["default_user_id"] == user_id
    assert meta["default_character_id"] == char_id

    bad_send = client.post(
        "/api/messages",
        json={"user_id": user_id, "character_id": char_id, "text": "   "},
    )
    assert bad_send.status_code == 400

    good_send = client.post(
        "/api/messages",
        json={"user_id": user_id, "character_id": char_id, "text": "你好"},
    )
    assert good_send.status_code == 201
    assert good_send.get_json()["text"] == "你好"

    timeline = client.get(
        f"/api/messages?user_id={user_id}&character_id={char_id}"
    ).get_json()
    assert timeline["is_typing"] is True
    assert timeline["pending_inputs"] == 1

    new_user = client.post("/api/users/test", json={"nickname": "测试小明"})
    assert new_user.status_code == 201
    assert new_user.get_json()["nickname"] == "测试小明"
    assert new_user.get_json()["platform_id"].startswith("wxid_webchat_")


def test_validate_bind_host_defaults_to_loopback_only():
    assert validate_bind_host("127.0.0.1") == "127.0.0.1"
    assert validate_bind_host("localhost") == "localhost"
    with pytest.raises(RuntimeError):
        validate_bind_host("0.0.0.0")
    assert validate_bind_host("0.0.0.0", allow_non_loopback=True) == "0.0.0.0"


def test_snapshot_list_and_clone_user_slice_with_safety_guards():
    snapshot_db, user_id, char_id = _seed_db(db_name="coke_snapshot_test")
    other_uid = str(ObjectId())
    snapshot_db["users"].insert_one(
        {
            "_id": ObjectId(other_uid),
            "name": "other",
            "is_character": False,
            "platforms": {"wechat": {"id": "wxid_other", "nickname": "路人"}},
        }
    )
    snapshot_db["relations"].insert_one({"uid": user_id, "cid": char_id})
    snapshot_db["relations"].insert_one({"uid": other_uid, "cid": char_id})
    snapshot_db["conversations"].insert_one(
        {
            "platform": "wechat",
            "talkers": [{"id": "wxid_test_user"}, {"id": "wxid_coke"}],
            "conversation_info": {"chat_history": []},
        }
    )
    snapshot_db["inputmessages"].insert_one(
        {
            "from_user": user_id,
            "to_user": char_id,
            "input_timestamp": 1_700_000_000,
            "message": "历史消息",
            "status": "handled",
        }
    )
    snapshot_db["inputmessages"].insert_one(
        {
            "from_user": other_uid,
            "to_user": char_id,
            "input_timestamp": 1_700_000_010,
            "message": "别人的消息",
            "status": "handled",
        }
    )
    snapshot_db["reminders"].insert_one(
        {
            "user_id": user_id,
            "status": "active",
            "title": "过期提醒",
            "next_trigger_time": 1_699_999_000,
        }
    )
    snapshot_db["reminders"].insert_one(
        {
            "user_id": user_id,
            "status": "active",
            "title": "未来提醒",
            "next_trigger_time": 1_800_000_000,
        }
    )
    snapshot_db["notes"].insert_one({"user_id": user_id, "content": "一条笔记"})
    snapshot_db["embeddings"].insert_one({"metadata": {"uid": user_id, "type": "user"}})
    snapshot_db["embeddings"].insert_one({"metadata": {"type": "character_knowledge"}})
    snapshot_db["embeddings"].insert_one({"metadata": {"uid": other_uid, "type": "user"}})

    listed = list_snapshot_users(snapshot_db, keyword="测试用户")
    assert len(listed) == 1
    assert listed[0]["id"] == user_id
    assert listed[0]["input_count"] == 1
    assert listed[0]["active_reminders"] == 2
    assert listed[0]["notes_count"] == 1
    assert listed[0]["embeddings_count"] == 1

    # Refuse writing into production DB or back into snapshot DB
    with pytest.raises(ValueError):
        clone_user_from_snapshot(snapshot_db, FakeDB(name="mymongo"), user_id)
    with pytest.raises(ValueError):
        clone_user_from_snapshot(snapshot_db, snapshot_db, user_id)

    target_db = FakeDB(name="coke_local_replay")
    result = clone_user_from_snapshot(
        snapshot_db,
        target_db,
        user_id,
        pause_overdue_reminders=True,
        now_ts=1_700_000_100,
    )
    assert result["preferred_character_id"] == char_id
    assert result["paused_overdue_reminders"] == 1
    assert result["counts"]["users"] == 2
    assert result["counts"]["relations"] == 1
    assert result["counts"]["conversations"] == 1
    assert result["counts"]["inputmessages"] == 1
    assert result["counts"]["notes"] == 1
    assert result["counts"]["embeddings"] == 2
    statuses = {doc["title"]: doc["status"] for doc in target_db["reminders"].docs}
    assert statuses == {"过期提醒": "disabled", "未来提醒": "active"}

    service = WebChatService(target_db, snapshot_db=snapshot_db)
    client = create_app(service=service).test_client()
    meta = client.get("/api/meta").get_json()
    assert meta["snapshot_enabled"] is True
    assert client.get("/api/snapshot/users?q=测试用户").status_code == 200
    assert (
        client.post(
            "/api/snapshot/clone",
            json={"user_id": user_id, "pause_overdue_reminders": False},
        ).status_code
        == 201
    )
