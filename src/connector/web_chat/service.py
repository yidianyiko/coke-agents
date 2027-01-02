"""MongoDB and Redis service layer for the local WeChat-style Web Chat simulator."""

from __future__ import annotations

import os
import secrets
import time
from typing import Any

from pymongo import ASCENDING, DESCENDING, MongoClient

from connector.web_chat.snapshot_cloner import (
    clone_user_from_snapshot,
    list_snapshot_users,
)
from conf.config import CONF
from util.redis_client import RedisClient
from util.redis_stream import publish_input_event

try:
    import redis as redis_package
except ImportError:  # pragma: no cover - optional dependency
    redis_package = None

DEFAULT_PLATFORM = "wechat"
DEFAULT_MESSAGE_LIMIT = 120
MAX_MESSAGE_LIMIT = 300
DEFAULT_REMINDER_LIMIT = 30
PRODUCTION_DB_NAMES = {"mymongo"}

USER_PROJECTION = {
    "_id": 1,
    "name": 1,
    "is_character": 1,
    "platforms": 1,
    "status": 1,
    "created_at": 1,
}

INPUT_PROJECTION = {
    "_id": 1,
    "from_user": 1,
    "to_user": 1,
    "platform": 1,
    "chatroom_name": 1,
    "message_type": 1,
    "message": 1,
    "status": 1,
    "error": 1,
    "input_timestamp": 1,
    "handled_timestamp": 1,
    "metadata": 1,
}

OUTPUT_PROJECTION = {
    "_id": 1,
    "from_user": 1,
    "to_user": 1,
    "platform": 1,
    "chatroom_name": 1,
    "message_type": 1,
    "message": 1,
    "status": 1,
    "source": 1,
    "expect_output_timestamp": 1,
    "output_timestamp": 1,
    "handled_timestamp": 1,
    "metadata": 1,
}

REMINDER_PROJECTION = {
    "_id": 1,
    "reminder_id": 1,
    "title": 1,
    "status": 1,
    "next_trigger_time": 1,
    "rrule": 1,
    "list_id": 1,
    "updated_at": 1,
    "created_at": 1,
}


def _to_int_timestamp(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)):
        ts = int(value)
        if ts > 100_000_000_000:
            return ts // 1000
        return ts
    return 0


def _safe_limit(value: int | None, default: int, maximum: int) -> int:
    if value is None:
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(parsed, 1), maximum)


def _display_nickname(doc: dict[str, Any], platform: str = DEFAULT_PLATFORM) -> str:
    platforms = doc.get("platforms")
    if isinstance(platforms, dict):
        platform_info = platforms.get(platform)
        if isinstance(platform_info, dict) and platform_info.get("nickname"):
            return str(platform_info["nickname"])
        for info in platforms.values():
            if isinstance(info, dict) and info.get("nickname"):
                return str(info["nickname"])
    name = doc.get("name")
    if name:
        return str(name)
    return str(doc.get("_id", ""))[-6:] or "未知"


def _platform_id(doc: dict[str, Any], platform: str = DEFAULT_PLATFORM) -> str:
    platforms = doc.get("platforms")
    if isinstance(platforms, dict):
        platform_info = platforms.get(platform)
        if isinstance(platform_info, dict) and platform_info.get("id"):
            return str(platform_info["id"])
    return ""


def _serialize_user(doc: dict[str, Any], platform: str = DEFAULT_PLATFORM) -> dict[str, Any]:
    platforms = doc.get("platforms")
    available_platforms = (
        sorted(str(k) for k in platforms.keys()) if isinstance(platforms, dict) else []
    )
    return {
        "id": str(doc.get("_id", "")),
        "nickname": _display_nickname(doc, platform),
        "name": str(doc.get("name") or ""),
        "platform_id": _platform_id(doc, platform),
        "platforms": available_platforms,
        "is_character": bool(doc.get("is_character")),
        "status": str(doc.get("status") or ""),
    }


def _normalize_platform(platform: str | None) -> str:
    cleaned = (platform or DEFAULT_PLATFORM).strip().lower()
    return cleaned or DEFAULT_PLATFORM


class WebChatService:
    """Handles user lookup, message sending, output delivery, and state inspection."""

    def __init__(
        self,
        db: Any,
        *,
        redis_client: Any = None,
        redis_stream_key: str = "coke:input",
        queue_mode: str = "poll",
        db_name: str = "",
        mongo_host: str = "",
        default_user_id: str = "",
        default_character_id: str = "",
        snapshot_db: Any = None,
        snapshot_db_name: str = "",
        listening_character_alias: str = "",
    ) -> None:
        self.db = db
        self.users = db["users"]
        self.inputmessages = db["inputmessages"]
        self.outputmessages = db["outputmessages"]
        self.redis_client = redis_client
        self.redis_stream_key = redis_stream_key
        self.queue_mode = queue_mode or "poll"
        self.db_name = db_name or str(getattr(db, "name", "") or "")
        self.mongo_host = mongo_host
        self.default_user_id = default_user_id
        self.default_character_id = default_character_id
        self.snapshot_db = snapshot_db
        self.snapshot_db_name = snapshot_db_name or (
            str(getattr(snapshot_db, "name", "") or "") if snapshot_db is not None else ""
        )
        self.listening_character_alias = listening_character_alias or str(
            CONF.get("default_character_alias", "")
        )

    def get_meta(self, platform: str = DEFAULT_PLATFORM) -> dict[str, Any]:
        safe_platform = _normalize_platform(platform)
        characters = [
            _serialize_user(doc, safe_platform)
            for doc in self.users.find(
                {"is_character": True}, projection=USER_PROJECTION
            ).limit(50)
        ]
        users = [
            _serialize_user(doc, safe_platform)
            for doc in self.users.find(
                {"is_character": {"$ne": True}}, projection=USER_PROJECTION
            ).limit(100)
        ]
        characters.sort(key=lambda item: item["nickname"].lower())
        users.sort(key=lambda item: item["nickname"].lower())

        default_character_id = self.default_character_id
        character_ids = {item["id"] for item in characters}
        if default_character_id not in character_ids and characters:
            preferred = next(
                (
                    item["id"]
                    for item in characters
                    if item["name"].lower()
                    == str(CONF.get("default_character_alias", "")).lower()
                ),
                None,
            )
            default_character_id = preferred or characters[0]["id"]

        default_user_id = self.default_user_id
        user_ids = {item["id"] for item in users}
        if default_user_id not in user_ids and users:
            default_user_id = users[0]["id"]

        return {
            "db_name": self.db_name,
            "mongo_host": self.mongo_host,
            "is_production_db": self.db_name in PRODUCTION_DB_NAMES,
            "queue_mode": self.queue_mode,
            "platform": safe_platform,
            "listening_character_alias": self.listening_character_alias,
            "snapshot_enabled": self.snapshot_db is not None,
            "snapshot_db_name": self.snapshot_db_name,
            "default_user_id": default_user_id,
            "default_character_id": default_character_id,
            "characters": characters,
            "users": users,
        }

    def list_snapshot_users(self, *, keyword: str = "", limit: int = 40) -> list[dict[str, Any]]:
        if self.snapshot_db is None:
            raise ValueError("未配置快照源库 (WEB_CHAT_SNAPSHOT_DB)")
        return list_snapshot_users(self.snapshot_db, keyword=keyword, limit=limit)

    def clone_snapshot_user(
        self,
        user_id: str,
        *,
        pause_overdue_reminders: bool = False,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        if self.snapshot_db is None:
            raise ValueError("未配置快照源库 (WEB_CHAT_SNAPSHOT_DB)")
        return clone_user_from_snapshot(
            self.snapshot_db,
            self.db,
            user_id,
            pause_overdue_reminders=pause_overdue_reminders,
            now_ts=now_ts,
        )

    def create_test_user(
        self,
        nickname: str,
        *,
        platform: str = DEFAULT_PLATFORM,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        cleaned_nickname = (nickname or "").strip()
        if not cleaned_nickname:
            raise ValueError("昵称不能为空")
        if len(cleaned_nickname) > 40:
            raise ValueError("昵称长度不能超过 40 个字符")

        safe_platform = _normalize_platform(platform)
        now = int(now_ts if now_ts is not None else time.time())
        platform_uid = f"wxid_webchat_{secrets.token_hex(6)}"
        doc = {
            "created_at": now,
            "is_character": False,
            "name": cleaned_nickname,
            "platforms": {
                safe_platform: {
                    "id": platform_uid,
                    "nickname": cleaned_nickname,
                }
            },
            "status": "active",
            "metadata": {"created_by": "web_chat"},
        }
        result = self.users.insert_one(doc)
        doc["_id"] = result.inserted_id
        return _serialize_user(doc, safe_platform)

    def send_message(
        self,
        user_id: str,
        character_id: str,
        text: str,
        *,
        platform: str = DEFAULT_PLATFORM,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        clean_user_id = (user_id or "").strip()
        clean_character_id = (character_id or "").strip()
        if not clean_user_id:
            raise ValueError("user_id 不能为空")
        if not clean_character_id:
            raise ValueError("character_id 不能为空")
        if text is None or not str(text).strip():
            raise ValueError("消息内容不能为空")

        safe_platform = _normalize_platform(platform)
        now = int(now_ts if now_ts is not None else time.time())
        message_doc = {
            "input_timestamp": now,
            "handled_timestamp": now,
            "status": "pending",
            "from_user": clean_user_id,
            "platform": safe_platform,
            "chatroom_name": None,
            "to_user": clean_character_id,
            "message_type": "text",
            "message": str(text),
            "metadata": {"source": "web_chat"},
        }
        result = self.inputmessages.insert_one(message_doc)
        inserted_id = str(result.inserted_id)

        if self.redis_client is not None:
            publish_input_event(
                self.redis_client,
                inserted_id,
                safe_platform,
                now,
                stream_key=self.redis_stream_key,
            )

        return {
            "id": inserted_id,
            "side": "user",
            "text": str(text),
            "message_type": "text",
            "source": "user",
            "status": "pending",
            "timestamp": now,
            "is_future": False,
            "error": "",
        }

    def poll_and_deliver_due_outputs(
        self,
        user_id: str,
        character_id: str,
        *,
        platform: str = DEFAULT_PLATFORM,
        now_ts: int | None = None,
    ) -> list[str]:
        now = int(now_ts if now_ts is not None else time.time())
        safe_platform = _normalize_platform(platform)
        due_docs = list(
            self.outputmessages.find(
                {
                    "platform": safe_platform,
                    "from_user": character_id,
                    "to_user": user_id,
                    "status": "pending",
                    "expect_output_timestamp": {"$lte": now},
                },
                projection=OUTPUT_PROJECTION,
            ).sort("expect_output_timestamp", ASCENDING)
        )
        delivered_ids: list[str] = []
        for doc in due_docs:
            result = self.outputmessages.update_one(
                {"_id": doc["_id"], "status": "pending"},
                {"$set": {"status": "handled", "handled_timestamp": now}},
            )
            if getattr(result, "modified_count", 0) == 1:
                delivered_ids.append(str(doc["_id"]))
        return delivered_ids

    def get_timeline(
        self,
        user_id: str,
        character_id: str,
        *,
        platform: str = DEFAULT_PLATFORM,
        limit: int = DEFAULT_MESSAGE_LIMIT,
        deliver_due: bool = True,
        include_future: bool = True,
        now_ts: int | None = None,
    ) -> dict[str, Any]:
        clean_user_id = (user_id or "").strip()
        clean_character_id = (character_id or "").strip()
        if not clean_user_id or not clean_character_id:
            raise ValueError("user_id 和 character_id 不能为空")

        safe_platform = _normalize_platform(platform)
        safe_limit = _safe_limit(limit, DEFAULT_MESSAGE_LIMIT, MAX_MESSAGE_LIMIT)
        now = int(now_ts if now_ts is not None else time.time())

        delivered_ids: list[str] = []
        if deliver_due:
            delivered_ids = self.poll_and_deliver_due_outputs(
                clean_user_id,
                clean_character_id,
                platform=safe_platform,
                now_ts=now,
            )

        input_docs = list(
            self.inputmessages.find(
                {
                    "platform": safe_platform,
                    "from_user": clean_user_id,
                    "to_user": clean_character_id,
                    "chatroom_name": None,
                },
                projection=INPUT_PROJECTION,
            )
            .sort("input_timestamp", DESCENDING)
            .limit(min(safe_limit + 20, MAX_MESSAGE_LIMIT + 20))
        )
        output_docs = list(
            self.outputmessages.find(
                {
                    "platform": safe_platform,
                    "from_user": clean_character_id,
                    "to_user": clean_user_id,
                    "chatroom_name": None,
                },
                projection=OUTPUT_PROJECTION,
            )
            .sort("expect_output_timestamp", DESCENDING)
            .limit(safe_limit)
        )

        messages: list[dict[str, Any]] = []
        pending_inputs = 0
        for doc in input_docs:
            status = str(doc.get("status") or "")
            if status == "pending":
                pending_inputs += 1
            messages.append(
                {
                    "id": str(doc.get("_id", "")),
                    "side": "user",
                    "text": str(doc.get("message") or ""),
                    "message_type": str(doc.get("message_type") or "text"),
                    "source": "user",
                    "status": status,
                    "timestamp": _to_int_timestamp(doc.get("input_timestamp")),
                    "is_future": False,
                    "error": str(doc.get("error") or ""),
                }
            )

        future_outputs = 0
        for doc in output_docs:
            status = str(doc.get("status") or "")
            expect_ts = _to_int_timestamp(
                doc.get("expect_output_timestamp")
                or doc.get("output_timestamp")
                or doc.get("handled_timestamp")
            )
            is_future = status == "pending" and expect_ts > now
            if is_future:
                future_outputs += 1
                if not include_future:
                    continue
            messages.append(
                {
                    "id": str(doc.get("_id", "")),
                    "side": "character",
                    "text": str(doc.get("message") or ""),
                    "message_type": str(doc.get("message_type") or "text"),
                    "source": str(doc.get("source") or "chat"),
                    "status": status,
                    "timestamp": expect_ts,
                    "is_future": is_future,
                    "error": "",
                }
            )

        messages.sort(key=lambda item: (item["timestamp"], item["id"]))
        if len(messages) > safe_limit:
            messages = messages[-safe_limit:]

        reminders_state, reminders = self._load_reminders(clean_user_id)

        return {
            "server_time": now,
            "messages": messages,
            "delivered_ids": delivered_ids,
            "is_typing": pending_inputs > 0,
            "pending_inputs": pending_inputs,
            "future_outputs": future_outputs,
            "reminders_state": reminders_state,
            "reminders": reminders,
        }

    def _load_reminders(self, user_id: str) -> tuple[str, list[dict[str, Any]]]:
        """Return (state, items) using ok / empty / unavailable three-state semantics."""
        try:
            reminders_coll = self.db["reminders"]
            docs = list(
                reminders_coll.find(
                    {"user_id": user_id},
                    projection=REMINDER_PROJECTION,
                )
                .sort("updated_at", DESCENDING)
                .limit(DEFAULT_REMINDER_LIMIT)
            )
        except Exception:
            return "unavailable", []

        if not docs:
            return "empty", []

        items = [
            {
                "id": str(doc.get("reminder_id") or doc.get("_id") or ""),
                "title": str(doc.get("title") or ""),
                "status": str(doc.get("status") or ""),
                "next_trigger_time": _to_int_timestamp(doc.get("next_trigger_time"))
                or None,
                "rrule": str(doc.get("rrule") or ""),
                "list_id": str(doc.get("list_id") or "inbox"),
            }
            for doc in docs
        ]
        items.sort(
            key=lambda item: (
                0 if item["status"] in {"active", "pending"} else 1,
                item["next_trigger_time"] if item["next_trigger_time"] else 10**12,
            )
        )
        return "ok", items


def build_service_from_config() -> WebChatService:
    explicit_uri = os.environ.get("WEB_CHAT_MONGO_URI")
    mongo_host = CONF["mongodb"]["mongodb_ip"]
    mongo_port = CONF["mongodb"]["mongodb_port"]
    db_name = os.environ.get("WEB_CHAT_MONGO_DB", CONF["mongodb"]["mongodb_name"])
    if explicit_uri:
        client = MongoClient(explicit_uri, serverSelectionTimeoutMS=3000)
        display_host = explicit_uri.split("@")[-1].rstrip("/")
    else:
        uri = f"mongodb://{mongo_host}:{mongo_port}/"
        client = MongoClient(uri, serverSelectionTimeoutMS=3000)
        display_host = f"{mongo_host}:{mongo_port}"

    queue_mode = str(CONF.get("queue_mode", "poll") or "poll")
    redis_client = None
    redis_stream_key = "coke:input"
    if queue_mode == "redis" and redis_package is not None:
        redis_conf = RedisClient.from_config()
        redis_client = redis_package.Redis(
            host=redis_conf.host, port=redis_conf.port, db=redis_conf.db
        )
        redis_stream_key = redis_conf.stream_key

    snapshot_db_name = (os.environ.get("WEB_CHAT_SNAPSHOT_DB") or "").strip()
    snapshot_db = client[snapshot_db_name] if snapshot_db_name else None

    return WebChatService(
        client[db_name],
        redis_client=redis_client,
        redis_stream_key=redis_stream_key,
        queue_mode=queue_mode,
        db_name=db_name,
        mongo_host=display_host,
        default_user_id=os.environ.get("COKE_TEST_USER_ID", ""),
        default_character_id=os.environ.get("COKE_TEST_CHARACTER_ID", ""),
        snapshot_db=snapshot_db,
        snapshot_db_name=snapshot_db_name,
        listening_character_alias=str(CONF.get("default_character_alias", "")),
    )
