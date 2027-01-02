# -*- coding: utf-8 -*-
import sys

sys.path.append(".")

import re
import time
import uuid

from util.log_util import get_logger

logger = get_logger(__name__)

from typing import Dict, List, Optional

from bson import ObjectId
from pymongo import MongoClient
from pymongo.collection import Collection

from conf.config import CONF


class ReminderDAO:
    """提醒任务数据访问层"""

    def __init__(
        self,
        mongo_uri: str = "mongodb://"
        + CONF["mongodb"]["mongodb_ip"]
        + ":"
        + CONF["mongodb"]["mongodb_port"]
        + "/",
        db_name: str = CONF["mongodb"]["mongodb_name"],
    ):
        """初始化 ReminderDAO"""
        self.client = MongoClient(mongo_uri)
        self.db = self.client[db_name]
        self.collection: Collection = self.db.reminders
        self.archive: Collection = self.db.reminders_archive

    def create_indexes(self):
        """创建必要的索引"""
        self.collection.create_index([("conversation_id", 1)])
        self.collection.create_index([("status", 1), ("next_trigger_time", 1)])
        self.collection.create_index([("reminder_id", 1)], unique=True)
        self.collection.create_index([("user_id", 1), ("status", 1)])
        self.collection.create_index([("list_id", 1), ("user_id", 1), ("status", 1)])
        self.archive.create_index([("user_id", 1), ("undo_at", -1)])
        self.archive.create_index([("reminder_id", 1)], unique=True)
        self.collection.create_index([("user_id", 1), ("undo_kind", 1), ("undo_at", -1)])
        logger.info("Reminder indexes created")

    def create_reminder(self, reminder_data: Dict) -> str:
        """
        创建新提醒

        Args:
            reminder_data: 提醒数据字典

        Returns:
            str: 插入的提醒ID

        Raises:
            ValueError: 如果 user_id 为空或缺失
        """
        user_id = reminder_data.get("user_id")
        if not user_id or (isinstance(user_id, str) and not user_id.strip()):
            raise ValueError("user_id is required and cannot be empty")

        if "reminder_id" not in reminder_data:
            reminder_data["reminder_id"] = str(uuid.uuid4())

        if "created_at" not in reminder_data:
            reminder_data["created_at"] = int(time.time())

        if "updated_at" not in reminder_data:
            reminder_data["updated_at"] = int(time.time())

        if "triggered_count" not in reminder_data:
            reminder_data["triggered_count"] = 0

        if "status" not in reminder_data:
            reminder_data["status"] = "active"

        if "list_id" not in reminder_data:
            reminder_data["list_id"] = "inbox"

        result = self.collection.insert_one(reminder_data)
        return str(result.inserted_id)

    def get_reminder_by_id(self, reminder_id: str) -> Optional[Dict]:
        """通过 reminder_id 获取提醒"""
        return self.collection.find_one({"reminder_id": reminder_id})

    def get_reminder_by_object_id(self, object_id: str) -> Optional[Dict]:
        """通过 MongoDB _id 获取提醒"""
        try:
            oid = ObjectId(object_id)
            return self.collection.find_one({"_id": oid})
        except (TypeError, ValueError):
            return None

    def find_pending_reminders(
        self,
        current_time: int,
        time_window: int = 60,
        lookahead: int = 0,
        exclude_conversation_ids: Optional[List[str]] = None,
    ) -> List[Dict]:
        """
        查找待触发的提醒

        Args:
            current_time: 当前时间戳
            time_window: 保留参数以保持API兼容性（不再使用）
            lookahead: 前瞻时间（秒），查询 current_time + lookahead 内的提醒
                       用于支持提醒分组合并（将相近时间的提醒一起查出来）
            exclude_conversation_ids: 需要跳过的被锁/冷却会话ID列表

        Returns:
            List[Dict]: 待触发的提醒列表

        Note:
            不再限制时间下界，避免错过的提醒永远无法触发。
            等待渠道回执的提醒处于 dispatching 状态，不参与调度。
            阶段二状态重构：confirmed/pending -> active

            trigger_time=None 的任务（inbox 待安排任务）会被自然过滤，
            因为 None 不满足 $lte 比较条件。
        """
        upper_bound = current_time + lookahead
        query: Dict = {
            "status": "active",
            "next_trigger_time": {"$lte": upper_bound},
            "$or": [
                {"next_retry_at": {"$exists": False}},
                {"next_retry_at": None},
                {"next_retry_at": {"$lte": current_time}},
            ],
        }
        if exclude_conversation_ids:
            query["conversation_id"] = {"$nin": list(exclude_conversation_ids)}
        return list(self.collection.find(query).sort("next_trigger_time", 1).limit(100))

    def find_reminders_by_conversation(
        self, conversation_id: str, status: Optional[str] = None
    ) -> List[Dict]:
        """查找会话的所有提醒"""
        query = {"conversation_id": conversation_id}
        if status:
            query["status"] = status
        return list(self.collection.find(query))

    def find_due_guard_candidates(
        self,
        user_id: str,
        conversation_id: Optional[str] = None,
        triggered_since: Optional[int] = None,
        limit: int = 50,
    ) -> List[Dict]:
        """提醒真值校验用的有界取数：只取"还没投递"和"刚投递过"的记录。

        发送前的到点断言校验只关心两类提醒：仍在排期中的（active），以及刚刚
        真的触发过、可以为"到点了"背书的（last_triggered_at 在窗口内）。更早的
        completed/triggered 历史给不了任何授权，所以过滤下推到 Mongo，避免每次
        命中正则就把该用户的全部历史拉进内存。

        conversation_id 为空的历史记录一并返回：老数据没有这个字段，把它们排除
        会让守卫在旧会话上静默失效，宁可多取一点由上层再过滤。
        """
        freshness: List[Dict] = [{"status": "active"}]
        if triggered_since is not None:
            freshness.append({"last_triggered_at": {"$gte": triggered_since}})
        query: Dict = {"user_id": user_id, "$or": freshness}
        if conversation_id:
            query["$and"] = [
                {
                    "$or": [
                        {"conversation_id": conversation_id},
                        {"conversation_id": {"$exists": False}},
                        {"conversation_id": None},
                    ]
                }
            ]
        return list(
            self.collection.find(query).sort("next_trigger_time", 1).limit(limit)
        )

    def find_reminders_by_user(
        self,
        user_id: str,
        status: Optional[str] = None,
        status_list: Optional[List[str]] = None,
    ) -> List[Dict]:
        """
        查找用户的所有提醒

        Args:
            user_id: 用户ID
            status: 单个状态过滤（向后兼容）
            status_list: 多个状态过滤，如 ["confirmed", "pending"]

        Note:
            支持 trigger_time=None 的任务，排序时 None 值会排在最后
        """
        query = {"user_id": user_id}
        if status_list:
            query["status"] = {"$in": status_list}
        elif status:
            query["status"] = status

        return list(self.collection.find(query).sort("next_trigger_time", 1))

    def filter_reminders(
        self,
        user_id: str,
        status_list: Optional[List[str]] = None,
        reminder_type: Optional[str] = None,
        keyword: Optional[str] = None,
        trigger_after: Optional[int] = None,
        trigger_before: Optional[int] = None,
    ) -> List[Dict]:
        """
        灵活筛选用户的提醒（阶段二新增）

        Args:
            user_id: 用户ID
            status_list: 状态过滤，可选值: ["active", "triggered", "completed"]
                        默认: ["active"] - 只查询未完成的提醒
            reminder_type: 提醒类型，可选值: "one_time" | "recurring"
            keyword: 关键字，模糊匹配 title
            trigger_after: 时间范围开始（Unix时间戳）
            trigger_before: 时间范围结束（Unix时间戳）

        Returns:
            List[Dict]: 匹配的提醒列表，按 trigger_time 升序排序
        """
        if status_list is None:
            status_list = ["active"]

        query = {"user_id": user_id, "status": {"$in": status_list}}

        if reminder_type == "one_time":
            query["$or"] = [
                {"rrule": None},
                {"rrule": ""},
                {"rrule": {"$exists": False}},
            ]
        elif reminder_type == "recurring":
            query["rrule"] = {"$nin": [None, ""]}

        if keyword and keyword.strip():
            safe_keyword = re.escape(keyword.strip())
            query["title"] = {"$regex": safe_keyword, "$options": "i"}

        if trigger_after is not None or trigger_before is not None:
            time_query = {}
            if trigger_after is not None:
                time_query["$gte"] = trigger_after
            if trigger_before is not None:
                time_query["$lte"] = trigger_before
            query["next_trigger_time"] = time_query

        return list(self.collection.find(query).sort("next_trigger_time", 1))


    def find_similar_reminder(
        self,
        user_id: str,
        title: str,
        trigger_time: int,
        recurrence_type: Optional[str] = None,
        time_tolerance: int = 300,
    ) -> Optional[Dict]:
        """
        查找相似的有效提醒（用于去重检查）

        去重判定规则：
        1. 同一用户
        2. 标题完全相同
        3. 触发时间在容差范围内（默认5分钟）
        4. 周期类型相同
        5. 状态为有效状态（active）

        Args:
            user_id: 用户ID
            title: 提醒标题
            trigger_time: 触发时间戳
            recurrence_type: 周期类型（none/daily/weekly等）
            time_tolerance: 时间容差（秒），默认300秒（5分钟）

        Returns:
            Optional[Dict]: 找到的相似提醒，或 None

        Note:
            阶段二状态重构：confirmed/pending -> active
        """
        normalized_recurrence = (
            None if recurrence_type in (None, "none") else recurrence_type
        )

        query = {
            "user_id": user_id,
            "title": title,
            "status": "active",
            "next_trigger_time": {
                "$gte": trigger_time - time_tolerance,
                "$lte": trigger_time + time_tolerance,
            },
        }

        if normalized_recurrence is None:
            query["$or"] = [{"recurrence.type": None}, {"recurrence.enabled": False}]
        else:
            query["recurrence.type"] = normalized_recurrence

        return self.collection.find_one(query)

    def update_reminder(self, reminder_id: str, update_data: Dict) -> bool:
        """
        更新提醒

        Args:
            reminder_id: 提醒ID
            update_data: 要更新的数据

        Returns:
            bool: 更新是否成功
        """
        update_data["updated_at"] = int(time.time())
        result = self.collection.update_one(
            {"reminder_id": reminder_id}, {"$set": update_data}
        )
        return result.modified_count > 0

    def rebase_user_reminders(
        self, user_id: str, old_timezone: str, new_timezone: str
    ) -> int:
        from util.rrule_util import compute_next_occurrences
        from util.timezone_util import rebase_wall_clock, resolve_tz

        target_zone = resolve_tz(new_timezone)
        now_ts = int(time.time())
        rebased = 0
        for reminder in self.find_reminders_by_user(user_id, status="active"):
            reminder_id = reminder.get("reminder_id")
            if not reminder_id:
                continue
            source_tz = reminder.get("timezone") or old_timezone
            if resolve_tz(source_tz) == target_zone:
                continue
            try:
                update: Dict = {"timezone": new_timezone}
                trigger = reminder.get("next_trigger_time")
                dtstart = reminder.get("dtstart")
                rrule_str = reminder.get("rrule")

                if reminder.get("time_kind") == "relative":
                    pass
                elif dtstart:
                    next_list = compute_next_occurrences(
                        str(dtstart),
                        new_timezone,
                        str(rrule_str) if rrule_str else None,
                        after_ts=now_ts - 1 if rrule_str else None,
                        count=1,
                    )
                    if next_list:
                        update["next_trigger_time"] = next_list[0]
                elif trigger is not None:
                    update["next_trigger_time"] = rebase_wall_clock(
                        int(trigger), source_tz, new_timezone
                    )

                if self.update_reminder(reminder_id, update):
                    rebased += 1
            except Exception as e:
                logger.warning(f"跳过无法重定位的提醒 {reminder_id}: {e}")

        logger.info(
            f"用户 {user_id} 的提醒已从 {old_timezone} 重定位到 {new_timezone}，"
            f"共 {rebased} 条"
        )
        return rebased

    def complete_dispatch(
        self,
        reminder_id: str,
        pending_output_ids: List[str],
        next_trigger_time: Optional[int],
    ) -> bool:
        now_ts = int(time.time())
        update_data = {
            "status": "completed" if next_trigger_time is None else "active",
            "last_triggered_at": now_ts,
            "updated_at": now_ts,
        }
        if next_trigger_time is not None:
            update_data["next_trigger_time"] = next_trigger_time
        result = self.collection.update_one(
            {
                "reminder_id": reminder_id,
                "status": "dispatching",
                "pending_output_ids": pending_output_ids,
            },
            {
                "$set": update_data,
                "$inc": {"triggered_count": 1},
                "$unset": {
                    "delivery_attempts": "",
                    "next_retry_at": "",
                    "last_error": "",
                    "pending_output_ids": "",
                    "required_output_ids": "",
                    "dispatch_started_at": "",
                },
            },
        )
        return result.modified_count > 0

    def mark_dispatching(
        self,
        reminder_id: str,
        pending_output_ids: List[str],
        now_ts: Optional[int] = None,
        *,
        required_output_ids: Optional[List[str]] = None,
    ) -> bool:
        ts = int(now_ts if now_ts is not None else time.time())
        fields = {
            "status": "dispatching",
            "pending_output_ids": pending_output_ids,
            "dispatch_started_at": ts,
            "updated_at": ts,
        }
        update = {"$set": fields}
        if required_output_ids is not None:
            fields["required_output_ids"] = required_output_ids
        else:
            update["$unset"] = {"required_output_ids": ""}
        result = self.collection.update_one(
            {"reminder_id": reminder_id, "status": "active"},
            update,
        )
        return result.modified_count > 0

    def record_delivery_failure(
        self,
        reminder_id: str,
        reason: str,
        now_ts: Optional[int] = None,
        max_attempts: int = 3,
        *,
        pending_output_ids: Optional[List[str]] = None,
    ) -> Dict:
        query = {"reminder_id": reminder_id, "status": "active"}
        if pending_output_ids is not None:
            query.update(status="dispatching", pending_output_ids=pending_output_ids)
        doc = self.collection.find_one(query)
        if doc is None:
            return {"ok": False, "reason": "dispatch_changed"}
        query["delivery_attempts"] = doc.get("delivery_attempts")
        ts = int(now_ts if now_ts is not None else time.time())
        attempts = int(doc.get("delivery_attempts") or 0) + 1
        fields = {
            "delivery_attempts": attempts,
            "last_error": reason,
            "updated_at": ts,
        }
        unset = {
            "pending_output_ids": "",
            "required_output_ids": "",
            "dispatch_started_at": "",
        }
        if attempts >= max_attempts:
            rrule_str = doc.get("rrule")
            dtstart = doc.get("dtstart")
            upcoming: List[int] = []
            if rrule_str and dtstart:
                try:
                    from util.rrule_util import compute_next_occurrences

                    after_ts = max(int(doc.get("next_trigger_time") or 0), ts)
                    upcoming = compute_next_occurrences(
                        str(dtstart),
                        doc.get("timezone"),
                        str(rrule_str),
                        after_ts=after_ts,
                        count=1,
                    )
                except Exception as exc:
                    logger.warning(
                        "[REMINDER] 跳过本次周期提醒失败: reminder_id=%s err=%s",
                        reminder_id,
                        exc,
                    )
            if upcoming:
                fields.update(
                    status="active",
                    delivery_attempts=0,
                    next_trigger_time=upcoming[0],
                    last_missed_at=ts,
                    missed_count=int(doc.get("missed_count") or 0) + 1,
                )
                unset["next_retry_at"] = ""
            else:
                fields.update(status="failed", failure_reason=reason, failed_at=ts)
                unset["next_retry_at"] = ""
        else:
            backoff_schedule = (30, 120, 600)
            delay = backoff_schedule[min(attempts - 1, len(backoff_schedule) - 1)]
            fields.update(status="active", next_retry_at=ts + delay)
        result = self.collection.update_one(query, {"$set": fields, "$unset": unset})
        if not result.modified_count:
            return {"ok": False, "reason": "dispatch_changed"}

        log = logger.error if fields["status"] == "failed" else logger.warning
        log(
            "[REMINDER] 投递失败: reminder_id=%s status=%s attempts=%d reason=%s",
            reminder_id,
            fields["status"],
            attempts,
            reason,
        )
        outcome = {"ok": True, "status": fields["status"], "attempts": attempts}
        if "next_retry_at" in fields:
            outcome["next_retry_at"] = fields["next_retry_at"]
        return outcome

    def cancel_reminder(self, reminder_id: str) -> bool:
        """取消提醒"""
        return self.update_reminder(reminder_id, {"status": "cancelled"})

    def complete_reminder(self, reminder_id: str) -> bool:
        """完成提醒（非周期提醒触发后）"""
        return self.update_reminder(reminder_id, {"status": "completed"})

    def delete_reminder(self, reminder_id: str) -> bool:
        """删除提醒（硬删，无归档）。副作用面请用 archive_reminder——
        删错要能撤回（§十）。"""
        result = self.collection.delete_one({"reminder_id": reminder_id})
        return result.deleted_count > 0

    def archive_reminder(
        self, reminder_id: str, undo_op_id: str, undo_at: int
    ) -> Optional[Dict]:
        """删除=整条搬进归档表（全字段原样），带上撤回坐标。
        返回被归档的文档；找不到返回 None。"""
        doc = self.collection.find_one({"reminder_id": reminder_id})
        if not doc:
            return None
        archived = {
            key: value for key, value in doc.items() if key != "_id"
        }
        archived["undo_op_id"] = str(undo_op_id or "")
        archived["undo_kind"] = "delete"
        archived["undo_at"] = int(undo_at)
        self.archive.replace_one(
            {"reminder_id": reminder_id}, dict(archived), upsert=True
        )
        self.collection.delete_one({"reminder_id": reminder_id})
        return archived

    def find_archived_since(self, user_id: str, since_ts: int) -> List[Dict]:
        """窗口内归档的条目（撤回用）。"""
        return list(
            self.archive.find(
                {"user_id": user_id, "undo_at": {"$gte": int(since_ts)}}
            ).sort("undo_at", -1)
        )

    def find_latest_archived(self, user_id: str) -> Optional[Dict]:
        """最近一条归档（用于区分"没有可撤回的"和"过期了"——两种事实
        两句话，§十判据2/3）。"""
        return self.archive.find_one(
            {"user_id": user_id}, sort=[("undo_at", -1)]
        )

    def restore_archived(self, reminder_id: str) -> Optional[Dict]:
        """从归档搬回 reminders（逐字还原：标题/时间/重复设置原样）。"""
        doc = self.archive.find_one({"reminder_id": reminder_id})
        if not doc:
            return None
        restored = {
            key: value
            for key, value in doc.items()
            if key not in ("_id", "undo_op_id", "undo_kind", "undo_at")
        }
        self.collection.replace_one(
            {"reminder_id": reminder_id}, dict(restored), upsert=True
        )
        self.archive.delete_one({"reminder_id": reminder_id})
        return restored

    def restore_latest_undo(
        self, user_id: str, now_ts: int, window_seconds: int = 600
    ) -> Optional[Dict]:
        since_ts = int(now_ts) - int(window_seconds)
        archived_doc = self.archive.find_one(
            {"user_id": user_id, "undo_at": {"$gte": since_ts}},
            sort=[("undo_at", -1)],
        )
        complete_doc = self.collection.find_one(
            {
                "user_id": user_id,
                "undo_kind": "complete",
                "undo_at": {"$gte": since_ts},
            },
            sort=[("undo_at", -1)],
        )
        if not archived_doc and not complete_doc:
            return None

        arch_ts = int(archived_doc.get("undo_at") or 0) if archived_doc else -1
        comp_ts = int(complete_doc.get("undo_at") or 0) if complete_doc else -1
        if arch_ts >= comp_ts and archived_doc:
            return self.restore_archived(str(archived_doc["reminder_id"]))

        assert complete_doc is not None
        rid = str(complete_doc["reminder_id"])
        prior_status = str(complete_doc.get("prior_status") or "active")
        self.collection.update_one(
            {"reminder_id": rid},
            {
                "$set": {"status": prior_status, "updated_at": int(now_ts)},
                "$unset": {
                    "prior_status": "",
                    "undo_kind": "",
                    "undo_op_id": "",
                    "undo_at": "",
                    "completed_at": "",
                },
            },
        )
        return self.collection.find_one({"reminder_id": rid})

    def delete_all_by_user(self, user_id: str) -> int:
        """
        删除用户的所有待办提醒

        Args:
            user_id: 用户ID

        Returns:
            int: 删除的提醒数量

        Note:
            阶段二状态重构：confirmed/pending -> active
        """
        result = self.collection.delete_many({"user_id": user_id, "status": "active"})
        logger.info(f"Deleted {result.deleted_count} reminders for user {user_id}")
        return result.deleted_count

    def delete_reminders_by_ids_archived(
        self,
        user_id: str,
        expected_ids: List[str],
        reason: str = "user_delete",
        archive_dao=None,
        verify_exact_set: bool = False,
    ) -> Dict:
        """Snapshot-bound deletion that archives reminders with undo metadata."""
        normalized_expected = [
            str(rid).strip() for rid in (expected_ids or []) if str(rid).strip()
        ]
        expected_set = set(normalized_expected)

        live_docs = self.find_reminders_by_user(user_id, status="active")
        live_by_id = {
            str(doc.get("reminder_id")): doc
            for doc in live_docs
            if isinstance(doc, dict) and doc.get("reminder_id")
        }
        live_set = set(live_by_id.keys())
        expected_sorted = sorted(expected_set)
        live_sorted = sorted(live_set)

        is_mismatch = (
            expected_set != live_set
            if verify_exact_set
            else not expected_set.issubset(live_set)
        )
        if is_mismatch:
            return {
                "ok": False,
                "reason": "snapshot_mismatch",
                "expected_ids": expected_sorted,
                "live_ids": live_sorted,
                "missing_ids": sorted(expected_set - live_set),
                "unexpected_ids": (
                    sorted(live_set - expected_set) if verify_exact_set else []
                ),
                "deleted_count": 0,
                "archived_ids": [],
                "deleted_reminders": [],
            }

        undo_op_id = str(uuid.uuid4())
        undo_at = int(time.time())
        archived_docs: List[Dict] = []
        archived_ids: List[str] = []

        for rid in expected_sorted:
            archived_doc: Optional[Dict] = None
            if archive_dao is not None and hasattr(archive_dao, "archive_reminder"):
                archived_doc = archive_dao.archive_reminder(rid, undo_op_id, undo_at)
            elif archive_dao is not None and hasattr(archive_dao, "replace_one"):
                source_doc = live_by_id[rid]
                payload = {
                    key: value for key, value in source_doc.items() if key != "_id"
                }
                payload["undo_op_id"] = undo_op_id
                payload["undo_kind"] = "delete"
                payload["undo_at"] = undo_at
                payload["archive_reason"] = reason
                archive_dao.replace_one({"reminder_id": rid}, dict(payload), upsert=True)
                self.collection.delete_one({"reminder_id": rid})
                archived_doc = payload
            else:
                archived_doc = self.archive_reminder(rid, undo_op_id, undo_at)
                if archived_doc is not None and hasattr(self.archive, "update_one"):
                    self.archive.update_one(
                        {"reminder_id": rid},
                        {"$set": {"archive_reason": reason}},
                    )
                    archived_doc["archive_reason"] = reason

            if archived_doc is not None:
                archived_doc.setdefault("archive_reason", reason)
                archived_docs.append(archived_doc)
                archived_ids.append(rid)

        logger.info(
            "Snapshot-bound archived %d reminders for user %s (reason=%s, undo_op_id=%s)",
            len(archived_docs),
            user_id,
            reason,
            undo_op_id,
        )
        return {
            "ok": True,
            "reason": reason,
            "undo_op_id": undo_op_id,
            "undo_at": undo_at,
            "deleted_count": len(archived_docs),
            "archived_ids": archived_ids,
            "deleted_reminders": archived_docs,
            "expected_ids": expected_sorted,
            "live_ids": live_sorted,
        }


    def find_reminders_by_keyword(
        self,
        user_id: str,
        keyword: str,
        status_list: Optional[List[str]] = None,
    ) -> List[Dict]:
        """
        根据关键字模糊匹配用户的提醒

        Args:
            user_id: 用户ID
            keyword: 搜索关键字，支持模糊匹配标题
            status_list: 状态过滤，默认只查有效提醒

        Returns:
            List[Dict]: 匹配的提醒列表

        Note:
            阶段二状态重构：confirmed/pending -> active
        """
        if status_list is None:
            status_list = ["active"]

        if not keyword or not keyword.strip():
            logger.warning(
                f"Empty keyword provided for user {user_id}, returning empty list"
            )
            return []

        safe_keyword = re.escape(keyword.strip())

        query = {
            "user_id": user_id,
            "status": {"$in": status_list},
            "title": {"$regex": safe_keyword, "$options": "i"},
        }
        return list(self.collection.find(query).sort("next_trigger_time", 1))



    def close(self):
        """关闭数据库连接"""
        self.client.close()


def ensure_indexes() -> bool:
    """开机建齐提醒相关索引。幂等，失败只记不抛。

    住在 DAO 层而不是 agent_runner：建索引是这张表自己的事，而把它放在启动
    模块里会逼着任何想测它的人 import agent_runner —— 那条 import 链会拉进
    agent_handler 的模块级 `MongoDBLockManager()`（构造时就 create_index），
    于是测试要么连真库、要么打补丁把假锁管理器烤进 sys.modules 毒化后面的
    用例。第一版就是这么写的，两种毛病都撞上了。

    `create_index` 幂等，重复调用只是一次元数据往返。

    Returns: True 建成，False 失败（调用方不该因此拒绝启动——缺索引是慢，
    不是错，而拒绝启动是把"慢"升级成"全停"）。
    """
    try:
        dao = ReminderDAO()
        try:
            dao.create_indexes()
            logger.info("提醒索引已就绪（含归档表）")
            return True
        finally:
            dao.close()
    except Exception as exc:
        logger.error(
            "[IndexEnsureFailed] 提醒索引创建失败，服务继续启动（查询会变慢）: %s",
            exc,
        )
        return False


if __name__ == "__main__":
    dao = ReminderDAO()
    dao.create_indexes()

    test_reminder = {
        "conversation_id": "test_conv_123",
        "user_id": "test_user_456",
        "character_id": "test_char_789",
        "title": "测试提醒",
        "next_trigger_time": int(time.time()) + 3600,
        "time_original": "1小时后",
        "timezone": "Asia/Shanghai",
        "recurrence": {"enabled": False},
        "requires_confirmation": False,
    }

    reminder_id = dao.create_reminder(test_reminder)
    logger.info(f"Created reminder: {reminder_id}")

    reminders = dao.find_reminders_by_user("test_user_456")
    logger.info(f"Found {len(reminders)} reminders")

    dao.close()
