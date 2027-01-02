"""Clone a single user's complete slice from a local snapshot DB into a replay DB."""

from __future__ import annotations

import time
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import DESCENDING

PRODUCTION_DB_NAMES = {"mymongo"}


def normalize_timestamp(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, (int, float)):
        ts = int(value)
        if ts > 100_000_000_000:
            return ts // 1000
        return ts
    return 0


def _display_nickname(doc: dict[str, Any], platform: str = "wechat") -> str:
    platforms = doc.get("platforms")
    if isinstance(platforms, dict):
        info = platforms.get(platform)
        if isinstance(info, dict) and info.get("nickname"):
            return str(info["nickname"])
        for other in platforms.values():
            if isinstance(other, dict) and other.get("nickname"):
                return str(other["nickname"])
    if doc.get("name"):
        return str(doc["name"])
    return str(doc.get("_id", ""))[-6:] or "未知"


def _platform_ids(doc: dict[str, Any]) -> list[str]:
    platforms = doc.get("platforms")
    if not isinstance(platforms, dict):
        return []
    ids: list[str] = []
    for info in platforms.values():
        if isinstance(info, dict) and info.get("id"):
            ids.append(str(info["id"]))
    return ids


def _assert_safe_target_db(snapshot_db: Any, target_db: Any) -> None:
    snapshot_name = str(getattr(snapshot_db, "name", "") or "")
    target_name = str(getattr(target_db, "name", "") or "")
    if not target_name:
        raise ValueError("目标数据库名不能为空")
    if target_name in PRODUCTION_DB_NAMES:
        raise ValueError(f"拒绝写入生产库名: {target_name}")
    if snapshot_name and target_name == snapshot_name:
        raise ValueError(f"拒绝写回快照源库: {target_name}")


def _upsert_docs(target_collection: Any, docs: list[dict[str, Any]]) -> int:
    if not docs:
        return 0
    count = 0
    for doc in docs:
        target_collection.replace_one({"_id": doc["_id"]}, doc, upsert=True)
        count += 1
    return count


def list_snapshot_users(
    snapshot_db: Any,
    *,
    keyword: str = "",
    limit: int = 40,
) -> list[dict[str, Any]]:
    """List non-character users from snapshot_db with activity/reminder/memory stats."""
    safe_limit = min(max(int(limit), 1), 100)
    needle = (keyword or "").strip().lower()

    user_docs = list(
        snapshot_db["users"].find(
            {"is_character": {"$ne": True}},
            projection={"_id": 1, "name": 1, "platforms": 1, "status": 1},
        )
    )

    input_stats: dict[str, dict[str, int]] = {}
    for row in snapshot_db["inputmessages"].aggregate(
        [
            {
                "$group": {
                    "_id": "$from_user",
                    "count": {"$sum": 1},
                    "last_ts": {"$max": "$input_timestamp"},
                }
            }
        ]
    ):
        uid = str(row.get("_id") or "")
        if uid:
            input_stats[uid] = {
                "count": int(row.get("count") or 0),
                "last_ts": normalize_timestamp(row.get("last_ts")),
            }

    output_counts: dict[str, int] = {}
    for row in snapshot_db["outputmessages"].aggregate(
        [{"$group": {"_id": "$to_user", "count": {"$sum": 1}}}]
    ):
        uid = str(row.get("_id") or "")
        if uid:
            output_counts[uid] = int(row.get("count") or 0)

    reminder_stats: dict[str, dict[str, int]] = {}
    for row in snapshot_db["reminders"].aggregate(
        [
            {
                "$group": {
                    "_id": {"user_id": "$user_id", "status": "$status"},
                    "count": {"$sum": 1},
                }
            }
        ]
    ):
        key = row.get("_id") or {}
        uid = str(key.get("user_id") or "")
        status = str(key.get("status") or "")
        if not uid:
            continue
        bucket = reminder_stats.setdefault(uid, {"active": 0, "total": 0})
        cnt = int(row.get("count") or 0)
        bucket["total"] += cnt
        if status == "active":
            bucket["active"] += cnt

    notes_counts: dict[str, int] = {}
    for row in snapshot_db["notes"].aggregate(
        [{"$group": {"_id": "$user_id", "count": {"$sum": 1}}}]
    ):
        uid = str(row.get("_id") or "")
        if uid:
            notes_counts[uid] = int(row.get("count") or 0)

    embedding_counts: dict[str, int] = {}
    for row in snapshot_db["embeddings"].aggregate(
        [{"$group": {"_id": "$metadata.uid", "count": {"$sum": 1}}}]
    ):
        uid = str(row.get("_id") or "")
        if uid:
            embedding_counts[uid] = int(row.get("count") or 0)

    items: list[dict[str, Any]] = []
    for doc in user_docs:
        uid = str(doc["_id"])
        nickname = _display_nickname(doc)
        if needle and needle not in nickname.lower() and needle not in uid.lower():
            continue
        in_info = input_stats.get(uid, {"count": 0, "last_ts": 0})
        rem_info = reminder_stats.get(uid, {"active": 0, "total": 0})
        items.append(
            {
                "id": uid,
                "nickname": nickname,
                "status": str(doc.get("status") or ""),
                "input_count": in_info["count"],
                "output_count": output_counts.get(uid, 0),
                "last_activity_at": in_info["last_ts"],
                "active_reminders": rem_info["active"],
                "total_reminders": rem_info["total"],
                "notes_count": notes_counts.get(uid, 0),
                "embeddings_count": embedding_counts.get(uid, 0),
            }
        )

    items.sort(
        key=lambda item: (
            item["last_activity_at"],
            item["input_count"],
            item["active_reminders"],
        ),
        reverse=True,
    )
    return items[:safe_limit]


def clone_user_from_snapshot(
    snapshot_db: Any,
    target_db: Any,
    user_id: str,
    *,
    pause_overdue_reminders: bool = False,
    include_shared_knowledge: bool = True,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Copy a user's full related data from snapshot_db into target_db."""
    _assert_safe_target_db(snapshot_db, target_db)
    clean_uid = (user_id or "").strip()
    if not clean_uid:
        raise ValueError("user_id 不能为空")

    try:
        user_oid = ObjectId(clean_uid)
    except (InvalidId, TypeError) as exc:
        raise ValueError(f"无效的 user_id: {clean_uid}") from exc

    user_doc = snapshot_db["users"].find_one({"_id": user_oid})
    if user_doc is None:
        raise ValueError(f"快照中未找到用户: {clean_uid}")

    character_docs = list(snapshot_db["users"].find({"is_character": True}))
    platform_ids = _platform_ids(user_doc)
    now = int(now_ts if now_ts is not None else time.time())

    counts: dict[str, int] = {}

    users_to_copy = [user_doc] + [
        doc for doc in character_docs if doc["_id"] != user_doc["_id"]
    ]
    counts["users"] = _upsert_docs(target_db["users"], users_to_copy)

    relations = list(snapshot_db["relations"].find({"uid": clean_uid}))
    counts["relations"] = _upsert_docs(target_db["relations"], relations)

    conv_clauses: list[dict[str, Any]] = [
        {"conversation_info.chat_history.from_user": clean_uid},
        {"conversation_info.chat_history.to_user": clean_uid},
    ]
    if platform_ids:
        conv_clauses.append({"talkers.id": {"$in": platform_ids}})
    conversations = list(snapshot_db["conversations"].find({"$or": conv_clauses}))
    counts["conversations"] = _upsert_docs(target_db["conversations"], conversations)

    inputs = list(
        snapshot_db["inputmessages"].find(
            {"$or": [{"from_user": clean_uid}, {"to_user": clean_uid}]}
        )
    )
    counts["inputmessages"] = _upsert_docs(target_db["inputmessages"], inputs)

    outputs = list(
        snapshot_db["outputmessages"].find(
            {"$or": [{"from_user": clean_uid}, {"to_user": clean_uid}]}
        )
    )
    counts["outputmessages"] = _upsert_docs(target_db["outputmessages"], outputs)

    reminders = list(snapshot_db["reminders"].find({"user_id": clean_uid}))
    paused_overdue = 0
    if pause_overdue_reminders:
        for rem in reminders:
            trigger_ts = normalize_timestamp(rem.get("next_trigger_time"))
            if rem.get("status") == "active" and trigger_ts and trigger_ts <= now:
                rem = dict(rem)
                rem["status"] = "disabled"
                rem["updated_at"] = now
                paused_overdue += 1
            target_db["reminders"].replace_one({"_id": rem["_id"]}, rem, upsert=True)
        counts["reminders"] = len(reminders)
    else:
        counts["reminders"] = _upsert_docs(target_db["reminders"], reminders)

    reminders_archive = list(
        snapshot_db["reminders_archive"].find({"user_id": clean_uid})
    )
    counts["reminders_archive"] = _upsert_docs(
        target_db["reminders_archive"], reminders_archive
    )

    emb_query: dict[str, Any] = {"metadata.uid": clean_uid}
    if include_shared_knowledge:
        emb_query = {
            "$or": [
                {"metadata.uid": clean_uid},
                {"metadata.uid": {"$exists": False}},
            ]
        }
    embeddings = list(snapshot_db["embeddings"].find(emb_query))
    counts["embeddings"] = _upsert_docs(target_db["embeddings"], embeddings)

    notes = list(snapshot_db["notes"].find({"user_id": clean_uid}))
    counts["notes"] = _upsert_docs(target_db["notes"], notes)

    confusion = list(
        snapshot_db["model_confusion_events"].find({"user_id": clean_uid})
    )
    counts["model_confusion_events"] = _upsert_docs(
        target_db["model_confusion_events"], confusion
    )

    usage = list(snapshot_db["usage_records"].find({"user_id": clean_uid}))
    counts["usage_records"] = _upsert_docs(target_db["usage_records"], usage)

    browser_intents = list(snapshot_db["browser_intents"].find({"ownerId": clean_uid}))
    counts["browser_intents"] = _upsert_docs(
        target_db["browser_intents"], browser_intents
    )

    # Determine which character this user most recently talked to
    latest_input = snapshot_db["inputmessages"].find_one(
        {"from_user": clean_uid},
        projection={"to_user": 1},
        sort=[("input_timestamp", DESCENDING)],
    )
    preferred_char_id = str(latest_input.get("to_user") or "") if latest_input else ""
    if not preferred_char_id and character_docs:
        preferred_char_id = str(character_docs[0]["_id"])

    return {
        "user": {
            "id": clean_uid,
            "nickname": _display_nickname(user_doc),
        },
        "preferred_character_id": preferred_char_id,
        "target_db": str(target_db.name),
        "paused_overdue_reminders": paused_overdue,
        "counts": counts,
    }
