import os
import re
import time
from datetime import UTC, datetime, timedelta, timezone
from hashlib import sha256
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import DESCENDING, MongoClient

from admin_viewer.security import sanitize_text
from conf.config import CONF

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 50
DEFAULT_MESSAGE_LIMIT = 30
MAX_MESSAGE_LIMIT = 100
DISPLAY_TIMEZONE = timezone(timedelta(hours=8))
QUERY_TIMEOUT_MS = 1500

CONVERSATION_PROJECTION = {
    "_id": 1,
    "platform": 1,
    "talkers": 1,
    "updated_at": 1,
    "created_at": 1,
    "last_activity_at": 1,
}

DETAIL_CONVERSATION_PROJECTION = {
    "_id": 1,
    "platform": 1,
    "talkers": 1,
    "conversation_info.chat_history": 1,
}

MESSAGE_PROJECTION = {
    "_id": 1,
    "conversation_id": 1,
    "from_user": 1,
    "to_user": 1,
    "message": 1,
    "input_timestamp": 1,
    "output_timestamp": 1,
    "handled_timestamp": 1,
    "created_at": 1,
}


def create_mongo_db():
    explicit_uri = os.environ.get("ADMIN_VIEWER_MONGO_URI")
    if explicit_uri:
        client = MongoClient(explicit_uri)
        db_name = os.environ.get(
            "ADMIN_VIEWER_MONGO_DB", CONF["mongodb"]["mongodb_name"]
        )
        return client[db_name]
    uri = (
        f"mongodb://{CONF['mongodb']['mongodb_ip']}:"
        f"{CONF['mongodb']['mongodb_port']}/"
    )
    return MongoClient(uri)[CONF["mongodb"]["mongodb_name"]]


def _safe_limit(value: int | None, default: int, maximum: int) -> int:
    if value is None:
        return default
    return min(max(int(value), 1), maximum)


def _timestamp(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        timestamp = int(value)
        if timestamp > 100_000_000_000:
            return int(timestamp / 1000)
        return timestamp
    if isinstance(value, datetime):
        return int(value.replace(tzinfo=timezone.utc).timestamp())
    return None


def _format_timestamp(timestamp: int | None) -> str:
    if timestamp is None:
        return ""
    return (
        datetime.fromtimestamp(timestamp, tz=UTC)
        .astimezone(DISPLAY_TIMEZONE)
        .strftime("%Y-%m-%d %H:%M:%S")
    )


def _message_timestamp(doc: dict[str, Any]) -> int:
    timestamp_keys = (
        "input_timestamp",
        "output_timestamp",
        "handled_timestamp",
        "created_at",
    )
    for key in timestamp_keys:
        ts = _timestamp(doc.get(key))
        if ts is not None:
            return ts
    return 0


class ConversationRepository:
    def __init__(self, db):
        self.db = db
        self.conversations = db["conversations"]
        self.inputmessages = db["inputmessages"]
        self.outputmessages = db["outputmessages"]
        try:
            self.users = db["users"]
        except (KeyError, TypeError):
            self.users = None

    def list_conversations(
        self,
        *,
        keyword: str | None = None,
        platform: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
        since_ts: int | None = None,
    ) -> list[dict[str, Any]]:
        safe_page = max(int(page), 1)
        safe_page_size = _safe_limit(page_size, DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE)
        query: dict[str, Any] = {}
        if platform:
            query["platform"] = platform
        if since_ts:
            query["$or"] = [
                {"updated_at": {"$gte": since_ts}},
                {"created_at": {"$gte": since_ts}},
                {"conversation_info.chat_history.timestamp": {"$gte": since_ts}},
                {"conversation_info.chat_history.input_timestamp": {"$gte": since_ts}},
                {
                    "conversation_info.chat_history.handled_timestamp": {
                        "$gte": since_ts
                    }
                },
            ]
        if keyword:
            query["$and"] = [
                {
                    "$or": [
                        {
                            "talkers.nickname": {
                                "$regex": re.escape(keyword),
                                "$options": "i",
                            }
                        },
                        {
                            "talkers.id": {
                                "$regex": re.escape(keyword),
                                "$options": "i",
                            }
                        },
                        {
                            "conversation_info.chat_history.message": {
                                "$regex": re.escape(keyword),
                                "$options": "i",
                            }
                        },
                    ]
                }
            ]

        start = (safe_page - 1) * safe_page_size
        if hasattr(self.conversations, "aggregate"):
            rows = list(
                self.conversations.aggregate(
                    [
                        {"$match": query},
                        {
                            "$addFields": {
                                "history_activity_at": {
                                    "$max": {
                                        "$map": {
                                            "input": {
                                                "$ifNull": [
                                                    "$conversation_info.chat_history",
                                                    [],
                                                ]
                                            },
                                            "as": "message",
                                            "in": {
                                                "$max": [
                                                    {
                                                        "$ifNull": [
                                                            "$$message.timestamp",
                                                            0,
                                                        ]
                                                    },
                                                    {
                                                        "$ifNull": [
                                                            "$$message.input_timestamp",
                                                            0,
                                                        ]
                                                    },
                                                    {
                                                        "$ifNull": [
                                                            "$$message.output_timestamp",
                                                            0,
                                                        ]
                                                    },
                                                    {
                                                        "$ifNull": [
                                                            "$$message.handled_timestamp",
                                                            0,
                                                        ]
                                                    },
                                                    {
                                                        "$ifNull": [
                                                            "$$message.created_at",
                                                            0,
                                                        ]
                                                    },
                                                ]
                                            },
                                        }
                                    }
                                }
                            }
                        },
                        {
                            "$addFields": {
                                "last_activity_at": {
                                    "$max": [
                                        {"$ifNull": ["$history_activity_at", 0]},
                                        {"$ifNull": ["$updated_at", 0]},
                                        {"$ifNull": ["$created_at", 0]},
                                    ]
                                }
                            }
                        },
                        {"$sort": {"last_activity_at": DESCENDING}},
                        {"$skip": start},
                        {"$limit": safe_page_size},
                        {"$project": CONVERSATION_PROJECTION},
                    ],
                    maxTimeMS=QUERY_TIMEOUT_MS,
                )
            )
        else:
            cursor = (
                self.conversations.find(query, projection=CONVERSATION_PROJECTION)
                .sort("updated_at", DESCENDING)
                .limit(safe_page * safe_page_size)
                .max_time_ms(QUERY_TIMEOUT_MS)
            )
            rows = list(cursor)[start : safe_page * safe_page_size]
        return [self._conversation_summary(row) for row in rows]

    def get_conversation_detail(
        self,
        conversation_id: str,
        *,
        limit: int = DEFAULT_MESSAGE_LIMIT,
        offset: int = 0,
    ) -> dict[str, Any] | None:
        try:
            object_id = ObjectId(conversation_id)
        except (InvalidId, TypeError):
            return None

        safe_limit = _safe_limit(limit, DEFAULT_MESSAGE_LIMIT, MAX_MESSAGE_LIMIT)
        safe_offset = max(int(offset), 0)
        conversation = self._find_conversation_with_history_page(
            object_id, safe_offset, safe_limit
        )
        if conversation is None:
            return None

        user_id = self._user_internal_id(conversation)
        messages = []
        total_messages = 0
        if user_id:
            messages, total_messages = self._user_message_page(
                user_id, safe_offset, safe_limit
            )
        if not messages:
            messages = self._history_messages(conversation)
            total_messages = int(conversation.get("total_messages") or len(messages))
        if not messages and safe_offset == 0:
            messages = self._fallback_collection_messages(object_id, safe_limit)
            total_messages = len(messages)
        messages.sort(key=lambda item: item["timestamp"] or 0, reverse=True)
        messages = messages[:safe_limit]
        next_offset = safe_offset + len(messages)

        return {
            "conversation_id": str(conversation["_id"]),
            "platform": sanitize_text(conversation.get("platform", "")),
            "participants": self._participants(conversation),
            "messages": messages,
            "has_more": next_offset < total_messages,
            "next_offset": next_offset,
        }

    def get_message_page(
        self,
        conversation_id: str,
        *,
        offset: int = 0,
        limit: int = DEFAULT_MESSAGE_LIMIT,
    ) -> dict[str, Any] | None:
        detail = self.get_conversation_detail(
            conversation_id, offset=offset, limit=limit
        )
        if detail is None:
            return None
        return {
            "messages": detail["messages"],
            "has_more": detail["has_more"],
            "next_offset": detail["next_offset"],
        }

    def get_dashboard_metrics(
        self, *, now_ts: int | None = None, days: int = 14, top_n: int = 10
    ) -> dict[str, Any]:
        now = int(now_ts or time.time())
        safe_days = _safe_limit(days, 14, 30)
        safe_top_n = _safe_limit(top_n, 10, 50)
        today_start = _day_start_timestamp(now)
        trend_start = today_start - (safe_days - 1) * 86400
        seven_day_start = today_start - 6 * 86400
        thirty_day_start = today_start - 29 * 86400

        users = self._dashboard_users()
        daily_stats = {
            today_start - offset * 86400: {"users": set(), "messages": 0}
            for offset in range(safe_days)
        }
        active_today = set()
        active_7d = set()
        active_30d = set()
        active_users = set()
        total_messages = 0
        user_stats = []
        user_ids = [str(user.get("_id", "")) for user in users if user.get("_id")]
        input_activity = self._activity_messages(
            self.inputmessages, "from_user", user_ids
        )
        output_activity = self._activity_messages(
            self.outputmessages, "to_user", user_ids
        )
        messages_by_user: dict[str, list[int]] = {user_id: [] for user_id in user_ids}
        for user_id, timestamp in input_activity + output_activity:
            if timestamp:
                messages_by_user.setdefault(user_id, []).append(timestamp)

        for user in users:
            user_id = str(user.get("_id", ""))
            if not user_id:
                continue
            message_timestamps = messages_by_user.get(user_id, [])
            if not message_timestamps:
                user_stats.append(self._empty_user_stat(user, user_id))
                continue

            total_messages += len(message_timestamps)
            active_users.add(user_id)
            first_activity = min(message_timestamps)
            last_activity = max(message_timestamps)
            active_days = {
                _day_start_timestamp(timestamp) for timestamp in message_timestamps
            }
            l7d = len([day for day in active_days if day >= seven_day_start])

            for timestamp in message_timestamps:
                if timestamp >= today_start:
                    active_today.add(user_id)
                if timestamp >= seven_day_start:
                    active_7d.add(user_id)
                if timestamp >= thirty_day_start:
                    active_30d.add(user_id)
                day_start = _day_start_timestamp(timestamp)
                if trend_start <= day_start <= today_start:
                    daily_stats[day_start]["users"].add(user_id)
                    daily_stats[day_start]["messages"] += 1

            active_span_days = max(
                1, int((last_activity - first_activity) / 86400) + 1
            )
            user_stats.append(
                {
                    "user_id": user_id,
                    "display_user": self._dashboard_user_label(user, user_id),
                    "message_count": len(message_timestamps),
                    "l7d": l7d,
                    "last_activity_at": last_activity,
                    "last_activity_text": _format_timestamp(last_activity),
                    "avg_daily_messages": round(
                        len(message_timestamps) / active_span_days, 2
                    ),
                }
            )

        user_stats.sort(
            key=lambda item: (
                item["l7d"],
                item["message_count"],
                item["last_activity_at"] or 0,
            ),
            reverse=True,
        )
        trend = []
        for offset in range(safe_days - 1, -1, -1):
            day_start = today_start - offset * 86400
            stats = daily_stats[day_start]
            trend.append(
                {
                    "date": datetime.fromtimestamp(
                        day_start, tz=DISPLAY_TIMEZONE
                    ).strftime("%Y-%m-%d"),
                    "label": datetime.fromtimestamp(
                        day_start, tz=DISPLAY_TIMEZONE
                    ).strftime("%m-%d"),
                    "active_users": len(stats["users"]),
                    "messages": stats["messages"],
                }
            )

        return {
            "summary": {
                "total_users": len(users),
                "active_users": len(active_users),
                "active_today": len(active_today),
                "active_7d": len(active_7d),
                "active_30d": len(active_30d),
                "total_messages": total_messages,
            },
            "trend": trend,
            "top_users": user_stats[:safe_top_n],
        }

    def _dashboard_users(self) -> list[dict[str, Any]]:
        if self.users is None:
            return []
        return list(
            self.users.find(
                {"is_character": {"$ne": True}},
                projection={"_id": 1, "platforms.wechat.id": 1},
            ).max_time_ms(QUERY_TIMEOUT_MS)
        )

    def _activity_messages(
        self, collection, user_field: str, user_ids: list[str]
    ) -> list[tuple[str, int]]:
        if not user_ids:
            return []
        docs = collection.find(
            {user_field: {"$in": user_ids}},
            projection={
                user_field: 1,
                "input_timestamp": 1,
                "output_timestamp": 1,
                "handled_timestamp": 1,
                "created_at": 1,
            },
        ).max_time_ms(QUERY_TIMEOUT_MS)
        return [
            (str(doc.get(user_field, "")), _message_timestamp(doc))
            for doc in docs
            if doc.get(user_field)
        ]

    def _empty_user_stat(self, user: dict[str, Any], user_id: str) -> dict[str, Any]:
        return {
            "user_id": user_id,
            "display_user": self._dashboard_user_label(user, user_id),
            "message_count": 0,
            "l7d": 0,
            "last_activity_at": None,
            "last_activity_text": "",
            "avg_daily_messages": 0,
        }

    def _dashboard_user_label(self, user: dict[str, Any], user_id: str) -> str:
        platforms = user.get("platforms", {}) if isinstance(user, dict) else {}
        wechat = platforms.get("wechat", {}) if isinstance(platforms, dict) else {}
        stable_id = wechat.get("id") or user_id
        return _anonymous_label("用户", str(stable_id))

    def _conversation_summary(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "conversation_id": str(row.get("_id", "")),
            "platform": sanitize_text(row.get("platform", "")),
            "display_user": self._display_user(row),
            "participants": self._participants(row),
            "last_activity_at": _timestamp(row.get("last_activity_at"))
            or _timestamp(row.get("updated_at"))
            or _timestamp(row.get("created_at")),
        }

    def _display_user(self, conversation: dict[str, Any]) -> str:
        participants = self._participants(conversation)
        for participant in participants:
            if participant.get("role") == "user":
                return participant["label"]
        if participants:
            return participants[0]["label"]
        return ""

    def _participants(self, conversation: dict[str, Any]) -> list[dict[str, str]]:
        participants = []
        for talker in conversation.get("talkers", []) or []:
            stable_id = str(talker.get("id") or talker.get("nickname") or "")
            nickname = str(talker.get("nickname") or "")
            role = "character" if "coke" in nickname.lower() else "user"
            prefix = "角色" if role == "character" else "用户"
            participants.append(
                {"role": role, "label": _anonymous_label(prefix, stable_id)}
            )
        return participants

    def _message_view(self, doc: dict[str, Any], side: str) -> dict[str, Any]:
        return {
            "message_id": str(doc.get("_id", "")),
            "timestamp": _message_timestamp(doc),
            "time_text": _format_timestamp(_message_timestamp(doc)),
            "side": side,
            "text": sanitize_text(doc.get("message", "")),
        }

    def _history_messages(self, conversation: dict[str, Any]) -> list[dict[str, Any]]:
        history = (
            conversation.get("conversation_info", {}).get("chat_history", []) or []
        )
        return [self._history_message_view(message) for message in history]

    def _history_message_view(self, message: dict[str, Any]) -> dict[str, Any]:
        timestamp = _message_timestamp(message)
        side = (
            "user"
            if _timestamp(message.get("input_timestamp")) is not None
            else "character"
        )
        return {
            "message_id": str(message.get("_id", "")),
            "timestamp": timestamp,
            "time_text": _format_timestamp(timestamp),
            "side": side,
            "text": sanitize_text(message.get("message", "")),
        }

    def _user_internal_id(self, conversation: dict[str, Any]) -> str | None:
        user_ids = set()
        identity_history = conversation.get("identity_history") or conversation.get(
            "conversation_info", {}
        ).get("chat_history", [])
        for item in identity_history or []:
            from_user = str(item.get("from_user") or "")
            to_user = str(item.get("to_user") or "")
            if _timestamp(item.get("input_timestamp")) is not None:
                if from_user:
                    user_ids.add(from_user)
            else:
                if to_user:
                    user_ids.add(to_user)
        if user_ids:
            return sorted(user_ids)[0]
        return None

    def _user_message_page(
        self, user_id: str, offset: int, limit: int
    ) -> tuple[list[dict[str, Any]], int]:
        fetch_limit = offset + limit + 1
        input_docs = list(
            self.inputmessages.find(
                {"from_user": user_id}, projection=MESSAGE_PROJECTION
            )
            .sort("input_timestamp", DESCENDING)
            .limit(fetch_limit)
            .max_time_ms(QUERY_TIMEOUT_MS)
        )
        output_docs = list(
            self.outputmessages.find(
                {"to_user": user_id}, projection=MESSAGE_PROJECTION
            )
            .sort("handled_timestamp", DESCENDING)
            .limit(fetch_limit)
            .max_time_ms(QUERY_TIMEOUT_MS)
        )
        messages = [
            self._message_view(doc, "user") for doc in input_docs
        ] + [self._message_view(doc, "character") for doc in output_docs]
        messages.sort(key=lambda item: item["timestamp"] or 0, reverse=True)
        page = messages[offset : offset + limit]
        visible_total = (
            offset + len(page) + (1 if len(messages) > offset + limit else 0)
        )
        return page, visible_total

    def _find_conversation_with_history_page(
        self, object_id: ObjectId, offset: int, limit: int
    ) -> dict[str, Any] | None:
        pipeline = [
            {"$match": {"_id": object_id}},
            {
                "$project": {
                    "_id": 1,
                    "platform": 1,
                    "talkers": 1,
                    "total_messages": {
                        "$size": {
                            "$ifNull": ["$conversation_info.chat_history", []]
                        }
                    },
                    "history": {"$ifNull": ["$conversation_info.chat_history", []]},
                }
            },
            {
                "$project": {
                    "_id": 1,
                    "platform": 1,
                    "talkers": 1,
                    "total_messages": 1,
                    "identity_history": {
                        "$map": {
                            "input": "$history",
                            "as": "item",
                            "in": {
                                "from_user": "$$item.from_user",
                                "to_user": "$$item.to_user",
                                "input_timestamp": "$$item.input_timestamp",
                            },
                        }
                    },
                    "conversation_info": {
                        "chat_history": {
                            "$slice": [
                                {
                                    "$reverseArray": "$history"
                                },
                                offset,
                                limit,
                            ]
                        }
                    },
                }
            },
        ]
        if hasattr(self.conversations, "aggregate"):
            docs = list(
                self.conversations.aggregate(pipeline, maxTimeMS=QUERY_TIMEOUT_MS)
            )
            if docs:
                return docs[0]
        return self.conversations.find_one(
            {"_id": object_id}, projection=DETAIL_CONVERSATION_PROJECTION
        )

    def _fallback_collection_messages(
        self, object_id: ObjectId, safe_limit: int
    ) -> list[dict[str, Any]]:
        query = {"conversation_id": str(object_id)}
        input_docs = list(
            self.inputmessages.find(query, projection=MESSAGE_PROJECTION)
            .sort("input_timestamp", DESCENDING)
            .limit(safe_limit)
            .max_time_ms(QUERY_TIMEOUT_MS)
        )
        output_docs = list(
            self.outputmessages.find(query, projection=MESSAGE_PROJECTION)
            .sort("output_timestamp", DESCENDING)
            .limit(safe_limit)
            .max_time_ms(QUERY_TIMEOUT_MS)
        )
        return [
            self._message_view(doc, "user") for doc in input_docs
        ] + [self._message_view(doc, "character") for doc in output_docs]


def _anonymous_label(prefix: str, stable_value: str) -> str:
    digest = sha256(stable_value.encode("utf-8", errors="ignore")).hexdigest()
    return f"{prefix}-{digest[:6]}"


def _day_start_timestamp(timestamp: int) -> int:
    return int(
        datetime.fromtimestamp(timestamp, tz=DISPLAY_TIMEZONE)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .timestamp()
    )
