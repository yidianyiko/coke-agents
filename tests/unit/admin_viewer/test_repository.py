from bson import ObjectId

from admin_viewer import repository
from admin_viewer.repository import ConversationRepository


class FakeCursor(list):
    def sort(self, *args, **kwargs):
        return self

    def limit(self, n):
        return FakeCursor(self[:n])

    def max_time_ms(self, n):
        self.max_time = n
        return self


class FakeCollection:
    def __init__(self, docs):
        self.docs = docs
        self.last_query = None
        self.last_projection = None
        self.find_count = 0

    def find(self, query, projection=None):
        self.find_count += 1
        self.last_query = query
        self.last_projection = projection
        return FakeCursor([doc for doc in self.docs if _matches_query(doc, query)])

    def find_one(self, query, projection=None):
        self.last_query = query
        self.last_projection = projection
        matches = [doc for doc in self.docs if _matches_query(doc, query)]
        return matches[0] if matches else None

    def aggregate(self, pipeline, **options):
        self.last_pipeline = pipeline
        self.last_max_time_ms = options.get("maxTimeMS")
        if any("$addFields" in stage for stage in pipeline):
            docs = [dict(doc) for doc in self.docs]
            for stage in pipeline:
                if "$match" in stage:
                    docs = [doc for doc in docs if _matches_query(doc, stage["$match"])]
                elif "$addFields" in stage:
                    for doc in docs:
                        doc["last_activity_at"] = _latest_activity(doc)
                elif "$sort" in stage:
                    sort_spec = stage["$sort"]
                    key, direction = next(iter(sort_spec.items()))
                    docs.sort(
                        key=lambda item: item.get(key) or 0,
                        reverse=direction == -1,
                    )
                elif "$skip" in stage:
                    docs = docs[stage["$skip"] :]
                elif "$limit" in stage:
                    docs = docs[: stage["$limit"]]
                elif "$project" in stage:
                    projection = stage["$project"]
                    self.last_projection = projection
                    docs = [
                        {
                            key: doc.get(key)
                            for key, included in projection.items()
                            if included
                        }
                        for doc in docs
                    ]
            return iter(docs)
        if not self.docs:
            return iter([])
        doc = dict(self.docs[0])
        history = doc.get("conversation_info", {}).get("chat_history", []) or []
        slice_args = pipeline[2]["$project"]["conversation_info"]["chat_history"][
            "$slice"
        ]
        offset = slice_args[1]
        limit = slice_args[2]
        doc["total_messages"] = len(history)
        doc["identity_history"] = [
            {
                "from_user": item.get("from_user"),
                "to_user": item.get("to_user"),
                "input_timestamp": item.get("input_timestamp"),
            }
            for item in history
        ]
        doc["conversation_info"] = {
            "chat_history": list(reversed(history))[offset : offset + limit]
        }
        return iter([doc])


class FakeDB(dict):
    def __getitem__(self, name):
        return dict.__getitem__(self, name)


def _matches_query(doc, query):
    for key, value in (query or {}).items():
        if key == "$and":
            if not all(_matches_query(doc, subquery) for subquery in value):
                return False
            continue
        if key == "$or":
            if not any(_matches_query(doc, subquery) for subquery in value):
                return False
            continue
        if key == "_id":
            if doc.get("_id") != value:
                return False
            continue

        actual = doc.get(key)
        if isinstance(value, dict):
            for operator, expected in value.items():
                if operator == "$ne" and actual == expected:
                    return False
                if operator == "$gte" and (actual is None or actual < expected):
                    return False
                if operator == "$in" and actual not in expected:
                    return False
            continue
        if actual != value:
            return False
    return True


def _latest_activity(doc):
    timestamps = [
        doc.get("updated_at") or 0,
        doc.get("created_at") or 0,
    ]
    for message in doc.get("conversation_info", {}).get("chat_history", []) or []:
        timestamps.extend(
            [
                message.get("timestamp") or 0,
                message.get("input_timestamp") or 0,
                message.get("output_timestamp") or 0,
                message.get("handled_timestamp") or 0,
                message.get("created_at") or 0,
            ]
        )
    return max(timestamps)


def test_list_conversations_returns_sanitized_allowlisted_fields():
    conv_id = ObjectId()
    db = FakeDB(
        conversations=FakeCollection(
            [
                {
                    "_id": conv_id,
                    "platform": "wechat",
                    "talkers": [
                        {
                            "id": "wxid_abcdef123456",
                            "nickname": "User 13812345678",
                        }
                    ],
                    "conversation_info": {"chat_history_str": "raw should not pass"},
                }
            ]
        ),
        inputmessages=FakeCollection([]),
        outputmessages=FakeCollection([]),
    )

    repo = ConversationRepository(db)
    rows = repo.list_conversations()

    assert set(rows[0]) == {
        "conversation_id",
        "platform",
        "display_user",
        "participants",
        "last_activity_at",
    }
    assert "User" not in str(rows[0])
    assert "raw should not pass" not in str(rows[0])
    assert "13812345678" not in str(rows[0])
    assert "wxid_abcdef123456" not in str(rows[0])
    assert rows[0]["display_user"].startswith("用户-")
    assert rows[0]["participants"][0]["label"].startswith("用户-")
    assert db["conversations"].last_projection is not None


def test_list_conversations_sorts_by_latest_chat_activity():
    older_doc_id = ObjectId()
    newest_chat_doc_id = ObjectId()
    db = FakeDB(
        conversations=FakeCollection(
            [
                {
                    "_id": older_doc_id,
                    "platform": "wechat",
                    "talkers": [{"id": "old-user", "nickname": "Old User"}],
                    "updated_at": 200,
                    "created_at": 100,
                    "conversation_info": {
                        "chat_history": [{"_id": "old-message", "input_timestamp": 210}]
                    },
                },
                {
                    "_id": newest_chat_doc_id,
                    "platform": "wechat",
                    "talkers": [{"id": "new-user", "nickname": "New User"}],
                    "updated_at": 150,
                    "created_at": 100,
                    "conversation_info": {
                        "chat_history": [{"_id": "new-message", "input_timestamp": 999}]
                    },
                },
            ]
        ),
        inputmessages=FakeCollection([]),
        outputmessages=FakeCollection([]),
    )

    repo = ConversationRepository(db)
    rows = repo.list_conversations(platform="wechat")

    assert [row["conversation_id"] for row in rows] == [
        str(newest_chat_doc_id),
        str(older_doc_id),
    ]
    assert rows[0]["last_activity_at"] == 999


def test_detail_merges_message_collections_without_raw_document_fields():
    conv_id = ObjectId()
    db = FakeDB(
        conversations=FakeCollection(
            [
                {
                    "_id": conv_id,
                    "platform": "wechat",
                    "talkers": [{"id": "wxid_private_user", "nickname": "真实昵称"}],
                }
            ]
        ),
        inputmessages=FakeCollection(
            [
                {
                    "_id": ObjectId(),
                    "conversation_id": str(conv_id),
                    "message": "phone 13812345678",
                    "input_timestamp": 10,
                    "status": "handled",
                }
            ]
        ),
        outputmessages=FakeCollection(
            [
                {
                    "_id": ObjectId(),
                    "conversation_id": str(conv_id),
                    "message": "email a@example.com",
                    "output_timestamp": 11,
                    "status": "sent",
                }
            ]
        ),
    )

    repo = ConversationRepository(db)
    detail = repo.get_conversation_detail(str(conv_id))

    assert set(detail) == {
        "conversation_id",
        "platform",
        "participants",
        "messages",
        "has_more",
        "next_offset",
    }
    assert "真实昵称" not in str(detail)
    assert "wxid_private_user" not in str(detail)
    assert detail["participants"][0]["label"].startswith("用户-")
    assert "13812345678" not in str(detail)
    assert "a@example.com" not in str(detail)
    assert set(detail["messages"][0]) == {
        "message_id",
        "timestamp",
        "time_text",
        "side",
        "text",
    }


def test_detail_prefers_full_chat_history_in_reverse_chronological_order():
    conv_id = ObjectId()
    db = FakeDB(
        conversations=FakeCollection(
            [
                {
                    "_id": conv_id,
                    "platform": "wechat",
                    "talkers": [],
                    "conversation_info": {
                        "chat_history": [
                            {
                                "_id": "m1",
                                "message": "old",
                                "input_timestamp": 10,
                            },
                            {
                                "_id": "m2",
                                "message": "newest phone 13812345678",
                                "handled_timestamp": 30,
                            },
                            {
                                "_id": "m3",
                                "message": "middle",
                                "input_timestamp": 20,
                            },
                        ]
                    },
                }
            ]
        ),
        inputmessages=FakeCollection([]),
        outputmessages=FakeCollection([]),
    )

    repo = ConversationRepository(db)
    detail = repo.get_conversation_detail(str(conv_id), limit=2)

    assert [message["message_id"] for message in detail["messages"]] == [
        "m2",
        "m3",
    ]
    assert [message["timestamp"] for message in detail["messages"]] == [30, 20]
    assert detail["messages"][0]["time_text"] == "1970-01-01 08:00:30"
    assert detail["messages"][0]["side"] == "character"
    assert "13812345678" not in detail["messages"][0]["text"]
    assert detail["has_more"] is True
    assert detail["next_offset"] == 2


def test_detail_can_load_next_message_page():
    conv_id = ObjectId()
    db = FakeDB(
        conversations=FakeCollection(
            [
                {
                    "_id": conv_id,
                    "platform": "wechat",
                    "talkers": [],
                    "conversation_info": {
                        "chat_history": [
                            {"_id": "m1", "message": "old", "input_timestamp": 10},
                            {"_id": "m2", "message": "new", "input_timestamp": 20},
                            {"_id": "m3", "message": "newest", "input_timestamp": 30},
                        ]
                    },
                }
            ]
        ),
        inputmessages=FakeCollection([]),
        outputmessages=FakeCollection([]),
    )

    repo = ConversationRepository(db)
    page = repo.get_message_page(str(conv_id), offset=2, limit=2)

    assert [message["message_id"] for message in page["messages"]] == ["m1"]
    assert page["has_more"] is False
    assert page["next_offset"] == 3


def test_detail_uses_user_message_collections_not_conversation_snapshot():
    conv_id = ObjectId()
    user_id = "user-internal"
    char_id = "character-internal"
    db = FakeDB(
        conversations=FakeCollection(
            [
                {
                    "_id": conv_id,
                    "platform": "wechat",
                    "talkers": [
                        {"id": "wxid_private", "nickname": "真实用户"},
                        {"id": "wxid_coke", "nickname": " coke "},
                    ],
                    "conversation_info": {
                        "chat_history": [
                            {
                                "_id": "snapshot-only",
                                "message": "snapshot only",
                                "input_timestamp": 30,
                                "from_user": user_id,
                                "to_user": char_id,
                            }
                        ]
                    },
                }
            ]
        ),
        inputmessages=FakeCollection(
            [
                {
                    "_id": "input-old",
                    "from_user": user_id,
                    "to_user": char_id,
                    "message": "old user message",
                    "input_timestamp": 10,
                },
                {
                    "_id": "input-new",
                    "from_user": user_id,
                    "to_user": char_id,
                    "message": "new user message",
                    "input_timestamp": 50,
                },
            ]
        ),
        outputmessages=FakeCollection(
            [
                {
                    "_id": "output-mid",
                    "from_user": char_id,
                    "to_user": user_id,
                    "message": "mid character message",
                    "handled_timestamp": 40,
                },
            ]
        ),
    )

    repo = ConversationRepository(db)
    detail = repo.get_conversation_detail(str(conv_id), limit=2)
    page = repo.get_message_page(str(conv_id), offset=2, limit=2)

    assert [message["message_id"] for message in detail["messages"]] == [
        "input-new",
        "output-mid",
    ]
    assert detail["has_more"] is True
    assert page["messages"][0]["message_id"] == "input-old"
    assert page["has_more"] is False


def test_detail_does_not_infer_unrelated_user_without_history_ids():
    conv_id = ObjectId()
    db = FakeDB(
        conversations=FakeCollection(
            [
                {
                    "_id": conv_id,
                    "platform": "wechat",
                    "talkers": [{"id": "wxid_private", "nickname": "真实用户"}],
                    "conversation_info": {"chat_history": []},
                }
            ]
        ),
        inputmessages=FakeCollection(
            [
                {
                    "_id": "unrelated-input",
                    "from_user": "other-user",
                    "message": "should not leak",
                    "input_timestamp": 50,
                }
            ]
        ),
        outputmessages=FakeCollection([]),
    )

    repo = ConversationRepository(db)
    detail = repo.get_conversation_detail(str(conv_id), limit=2)

    assert detail["messages"] == []
    assert detail["has_more"] is False


def test_dashboard_metrics_summarizes_user_activity():
    now_ts = 1_700_000_000
    today_start = int(
        repository.datetime.fromtimestamp(now_ts, tz=repository.DISPLAY_TIMEZONE)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .timestamp()
    )
    user_a = ObjectId()
    user_b = ObjectId()
    character = ObjectId()
    db = FakeDB(
        conversations=FakeCollection([]),
        users=FakeCollection(
            [
                {
                    "_id": user_a,
                    "is_character": False,
                    "platforms": {"wechat": {"id": "wxid_user_a"}},
                },
                {
                    "_id": user_b,
                    "is_character": False,
                    "platforms": {"wechat": {"id": "wxid_user_b"}},
                },
                {"_id": character, "is_character": True},
            ]
        ),
        inputmessages=FakeCollection(
            [
                {
                    "_id": "a-today-1",
                    "from_user": str(user_a),
                    "input_timestamp": today_start + 60,
                },
                {
                    "_id": "a-today-2",
                    "from_user": str(user_a),
                    "input_timestamp": today_start + 120,
                },
                {
                    "_id": "b-yesterday",
                    "from_user": str(user_b),
                    "input_timestamp": today_start - 86400 + 60,
                },
            ]
        ),
        outputmessages=FakeCollection(
            [
                {
                    "_id": "a-output",
                    "to_user": str(user_a),
                    "input_timestamp": today_start + 180,
                },
                {
                    "_id": "b-output-old",
                    "to_user": str(user_b),
                    "input_timestamp": today_start - 20 * 86400,
                },
            ]
        ),
    )

    repo = ConversationRepository(db)
    metrics = repo.get_dashboard_metrics(now_ts=now_ts, days=3, top_n=2)

    assert metrics["summary"] == {
        "total_users": 2,
        "active_users": 2,
        "active_today": 1,
        "active_7d": 2,
        "active_30d": 2,
        "total_messages": 5,
    }
    assert [day["messages"] for day in metrics["trend"]] == [0, 1, 3]
    assert [day["active_users"] for day in metrics["trend"]] == [0, 1, 1]
    assert metrics["top_users"][0]["user_id"] == str(user_a)
    assert metrics["top_users"][0]["message_count"] == 3
    assert metrics["top_users"][0]["l7d"] == 1
    assert metrics["top_users"][0]["display_user"].startswith("用户-")
    assert db["inputmessages"].find_count == 1
    assert db["outputmessages"].find_count == 1


def test_dashboard_metrics_normalizes_millisecond_timestamps():
    now_ts = 1_700_000_000
    today_start = int(
        repository.datetime.fromtimestamp(now_ts, tz=repository.DISPLAY_TIMEZONE)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .timestamp()
    )
    user_id = ObjectId()
    db = FakeDB(
        conversations=FakeCollection([]),
        users=FakeCollection(
            [
                {
                    "_id": user_id,
                    "is_character": False,
                    "platforms": {"wechat": {"id": "wxid_ms_user"}},
                }
            ]
        ),
        inputmessages=FakeCollection(
            [
                {
                    "_id": "ms-message",
                    "from_user": str(user_id),
                    "input_timestamp": (today_start + 60) * 1000,
                }
            ]
        ),
        outputmessages=FakeCollection([]),
    )

    repo = ConversationRepository(db)
    metrics = repo.get_dashboard_metrics(now_ts=now_ts, days=1, top_n=1)

    assert metrics["summary"]["active_today"] == 1
    assert metrics["trend"][0]["messages"] == 1
    assert metrics["top_users"][0]["last_activity_text"].startswith("2023-11-15")


def test_repository_rejects_invalid_conversation_id():
    repo = ConversationRepository(
        FakeDB(
            conversations=FakeCollection([]),
            inputmessages=FakeCollection([]),
            outputmessages=FakeCollection([]),
        )
    )

    assert repo.get_conversation_detail("not-an-object-id") is None


def test_create_mongo_db_uses_admin_viewer_uri(monkeypatch):
    captured = {}

    class FakeClient:
        def __init__(self, uri):
            captured["uri"] = uri

        def __getitem__(self, name):
            captured["db"] = name
            return {"name": name}

    monkeypatch.setenv("ADMIN_VIEWER_MONGO_URI", "mongodb://readonly@localhost:27017/")
    monkeypatch.setenv("ADMIN_VIEWER_MONGO_DB", "mymongo")
    monkeypatch.setattr(repository, "MongoClient", FakeClient)

    db = repository.create_mongo_db()

    assert captured == {
        "uri": "mongodb://readonly@localhost:27017/",
        "db": "mymongo",
    }
    assert db == {"name": "mymongo"}
