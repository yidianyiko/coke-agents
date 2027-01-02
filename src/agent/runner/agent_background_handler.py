# -*- coding: utf-8 -*-
"""
Agent Background Handler-Agno Version

后台任务处理模块，包括：
- 主动消息触发和生成
- 提醒任务派发
- 忙闲状态管理
"""

import sys

sys.path.append(".")
import random
import time
import traceback

from util.log_util import get_logger

logger = get_logger(__name__)
from agent.services.fact_envelope import facts_from_delivery_reminders
from agent.runner.agent_handler import handle_message
from conf.config import CONF


def _with_delivery_facts(metadata: dict, reminders: list) -> dict:
    """架构提交 1：投递元数据附加事实信封。

    facts 直接来自触发的权威文档（不是展示串），只加不改；任何失败都不
    影响真实投递。
    """
    try:
        facts = facts_from_delivery_reminders(reminders)
        if facts is not None:
            metadata["facts"] = facts
    except Exception:
        pass
    return metadata


from dao.conversation_dao import ConversationDAO
from dao.lock import MongoDBLockManager
from dao.mongo import MongoDBBase
from dao.user_dao import UserDAO
from util.time_util import date2str

target_user_alias = CONF.get("default_character_alias", "coke")
_characters_conf = (
    CONF.get("characters") or (CONF.get("aliyun") or {}).get("characters") or {}
)
target_user_id = _characters_conf.get(target_user_alias, "default_id")

typing_speed = 2.2
max_conversation_round = 50
proactive_frequency = 5338
proactive_chance = 0.03

conversation_dao = ConversationDAO()
user_dao = UserDAO()
lock_manager = MongoDBLockManager()
mongo = MongoDBBase()


HOLD_TIMEOUT = 3600

_lock_cooldown_cache: dict[str, float] = {}
LOCK_COOLDOWN_SECONDS = 5

PROACTIVE_STALE_THRESHOLD_SECONDS = int(
    (CONF.get("proactive") or {}).get("stale_threshold_seconds", 12 * 3600)
)
NEUTRAL_PROACTIVE_ACTION = (
    "自然地跟用户打个招呼、简短问候一下（比如问问最近怎么样、今天有什么打算），"
    "不要提起很久以前聊过的具体话题或没聊完的事情."
)


def _cleanup_cooldown_cache():
    """清理过期的冷却缓存条目"""
    now = time.time()
    expired_keys = [
        key
        for key, last_failed in _lock_cooldown_cache.items()
        if now - last_failed > LOCK_COOLDOWN_SECONDS * 2
    ]
    for key in expired_keys:
        _lock_cooldown_cache.pop(key, None)
    if expired_keys:
        logger.debug(f"清理了 {len(expired_keys)} 个过期的冷却缓存条目")


async def background_handler():
    """后台任务主处理函数"""
    is_proactive = False

    now = int(time.time())

    if now % proactive_frequency == 0:
        is_proactive = True

    if now % 60 == 0:
        _cleanup_cooldown_cache()

    if is_proactive:
        handle_proactive_message()

    await check_hold_messages()

    await handle_pending_future_message()

    await handle_pending_reminders()


async def check_hold_messages():
    """
     检查 hold 状态消息，超时或角色空闲时恢复为 pending

     解决问题：
    -P3: hold 状态消息无恢复机制
    -E3: hold 状态超时永久挂起
    """
    try:
        now = int(time.time())
        hold_messages = mongo.find_many("inputmessages", {"status": "hold"}, limit=100)

        if not hold_messages:
            return

        logger.info(f"[HOLD] 发现 {len(hold_messages)} 条 hold 状态消息")

        for msg in hold_messages:
            try:
                relation = mongo.find_one(
                    "relations",
                    {"uid": msg.get("from_user"), "cid": msg.get("to_user")},
                )

                character_status = "空闲"
                if relation:
                    character_status = relation.get("character_info", {}).get(
                        "status", "空闲"
                    )

                hold_started_at = msg.get("hold_started_at", now)
                is_timeout = (now - hold_started_at) > HOLD_TIMEOUT

                if character_status == "空闲" or is_timeout:
                    mongo.update_one(
                        "inputmessages",
                        {"_id": msg["_id"]},
                        {"$set": {"status": "pending", "hold_started_at": None}},
                    )
                    reason = "timeout" if is_timeout else "idle"
                    logger.info(f"[HOLD] 恢复 hold 消息: {msg['_id']}, reason={reason}")

            except Exception as e:
                logger.error(f"[HOLD] 检查 hold 消息失败: {msg.get('_id')}, error={e}")

    except Exception as e:
        logger.error(f"[HOLD] check_hold_messages 异常: {e}")


def handle_proactive_message():
    """处理主动消息触发"""
    try:
        logger.info("start character proactive agent...")
        now = int(time.time())
        date_str = date2str(now)
        characters = user_dao.find_characters({"name": target_user_alias})
        if not characters:
            characters = user_dao.find_characters(
                {"platforms.wechat.id": target_user_id}
            )
        if not characters:
            logger.warning(
                f"Cannot get character by name={target_user_alias} or wechat_id={target_user_id}, skip handle_proactive_message"
            )
            return
        character = characters[0]
        character_oid = str(character["_id"])

        current_script = mongo.find_one(
            "dailyscripts",
            {
                "date": date_str,
                "cid": target_user_id,
                "start_timestamp": {"$lt": now},
                "end_timestamp": {"$gt": now},
            },
        )

        if current_script is not None:
            if character.get("user_info", {}).get("status", {}).get(
                "status", "空闲"
            ) in ["空闲"]:
                logger.info("fetch all relations...")
                relations = mongo.find_many("relations", {"cid": character_oid})

                for relation in relations:
                    if relation.get("character_info", {}).get("status", "空闲") not in [
                        "空闲"
                    ]:
                        continue

                    user = user_dao.get_user_by_id(relation["uid"])
                    character = user_dao.get_user_by_id(relation["cid"])

                    user_platform = None
                    for plat in user.get("platforms", {}).keys():
                        if plat in character.get("platforms", {}):
                            user_platform = plat
                            break

                    if not user_platform:
                        logger.debug(
                            f"用户和角色没有共同平台，跳过: user={user.get('name')}"
                        )
                        continue

                    conversation = conversation_dao.get_private_conversation(
                        user_platform,
                        user["platforms"][user_platform]["id"],
                        character["platforms"][user_platform]["id"],
                    )

                    if conversation is None:
                        continue
                    if (
                        conversation.get("conversation_info", {}).get("action")
                        is not None
                    ):
                        continue

                    if proactive_chance < random.random():
                        continue

                    future_proactive_times = (
                        conversation.get("conversation_info", {})
                        .get("future", {})
                        .get("proactive_times", 0)
                    )
                    if future_proactive_times > 0:
                        if random.random() > (0.3**future_proactive_times):
                            continue

                    random_topics = [NEUTRAL_PROACTIVE_ACTION]
                    random_topic = random.sample(random_topics, 1)[0]
                    logger.info("发起主动话题..." + random_topic)

                    conversation["conversation_info"]["future"]["timestamp"] = int(
                        time.time()
                    )
                    conversation["conversation_info"]["future"]["action"] = random_topic
                    mongo.replace_one(
                        "conversations", {"_id": conversation["_id"]}, conversation
                    )

    except Exception:
        logger.error(traceback.format_exc())


async def handle_pending_future_message():
    """
    处理待发送的主动消息 (V2.4-使用统一入口)

    使用 handle_message 复用完整的 Phase 1 → 2 → 3 流程
    """
    lock = None
    conversation_id = None
    conversation = None
    original_future_timestamp = None

    try:
        now = int(time.time())
        conversations = conversation_dao.find_conversations(
            query={
                "conversation_info.future.action": {"$ne": None, "$exists": True},
                "conversation_info.future.timestamp": {"$lt": now, "$gt": now - 1800},
                "conversation_info.future.status": {"$nin": ["expired", "processing"]},
                "$or": [
                    {"conversation_info.future.proactive_times": {"$exists": False}},
                    {"conversation_info.future.proactive_times": {"$lt": 2}},
                ],
            }
        )

        if len(conversations) == 0:
            return

        conversation = conversations[0]
        conversation_id = str(conversation["_id"])

        now_time = time.time()
        last_failed = _lock_cooldown_cache.get(conversation_id, 0)
        if now_time - last_failed < LOCK_COOLDOWN_SECONDS:
            return

        logger.info(
            "try sending proactive message:"
            + str(conversation["conversation_info"]["future"])
        )

        def clear_invalid_future():
            """清除无效的 future 记录"""
            conversation["conversation_info"]["future"] = {}
            mongo.replace_one(
                "conversations", {"_id": conversation["_id"]}, conversation
            )
            logger.info(f"已清除无效的 future 记录: {conversation.get('_id')}")

        if len(conversation.get("talkers", [])) < 2:
            logger.warning(
                f"conversation talkers 不足2个，清除: {conversation.get('_id')}"
            )
            clear_invalid_future()
            return

        platform = conversation.get("platform", "wechat")
        users = user_dao.find_users(
            {f"platforms.{platform}.id": conversation["talkers"][0]["id"]}, 1
        )
        if not users:
            logger.warning(
                f"找不到用户: {conversation['talkers'][0]['id']} (platform={platform})，清除 future"
            )
            clear_invalid_future()
            return
        user = users[0]

        characters = user_dao.find_users(
            {f"platforms.{platform}.id": conversation["talkers"][1]["id"]}, 1
        )
        if not characters:
            logger.warning(
                f"找不到角色: {conversation['talkers'][1]['id']}，清除 future"
            )
            clear_invalid_future()
            return
        character = characters[0]

        logger.info(f"准备获取锁: conversation_id={conversation_id}")

        lock = await lock_manager.acquire_lock_async(
            "conversation", conversation_id, timeout=120, max_wait=1
        )
        if lock is None:
            _lock_cooldown_cache[conversation_id] = now_time
            existing_lock = lock_manager.get_lock_info("conversation", conversation_id)
            if existing_lock:
                logger.info(
                    f"获取锁失败，进入 {LOCK_COOLDOWN_SECONDS}s 冷却期: conversation_id={conversation_id}, "
                    f"lock_holder={existing_lock.get('owner_id', 'N/A')[:8]}, "
                    f"expires_at={existing_lock.get('expires_at')}"
                )
            else:
                logger.info(
                    f"获取锁失败，进入 {LOCK_COOLDOWN_SECONDS}s 冷却期: conversation_id={conversation_id}"
                )
            return

        _lock_cooldown_cache.pop(conversation_id, None)

        original_future_timestamp = conversation["conversation_info"]["future"].get(
            "timestamp"
        )
        modified_count = mongo.update_one(
            "conversations",
            {
                "_id": conversation["_id"],
                "conversation_info.future.timestamp": original_future_timestamp,
                "conversation_info.future.status": {"$nin": ["expired", "processing"]},
            },
            {"$set": {"conversation_info.future.status": "processing"}},
        )
        if modified_count == 0:
            logger.info(
                f"[FUTURE] future 消息已被其他进程处理，跳过: conversation_id={conversation_id}"
            )
            return

        from agent.runner.context import (
            context_prepare,
            detect_repeated_proactive_output,
            seconds_since_last_user_message,
        )

        context = context_prepare(user, character, conversation)

        try:
            future_action = conversation["conversation_info"]["future"].get(
                "action", ""
            )
            future_proactive_times = conversation["conversation_info"][
                "future"
            ].get("proactive_times", 0)

            chat_history = conversation.get("conversation_info", {}).get(
                "chat_history", []
            )
            character_user_id = str(character["_id"])

            user_silence_seconds = seconds_since_last_user_message(
                chat_history, str(user["_id"])
            )
            if (
                user_silence_seconds is not None
                and user_silence_seconds > PROACTIVE_STALE_THRESHOLD_SECONDS
            ):
                logger.info(
                    f"[FUTURE] 用户已沉默 {user_silence_seconds}s "
                    f"(> {PROACTIVE_STALE_THRESHOLD_SECONDS}s)，丢弃过时话题 "
                    f"'{future_action}'，改为中性问候"
                )
                future_action = NEUTRAL_PROACTIVE_ACTION

            proactive_forbidden_messages = detect_repeated_proactive_output(
                chat_history, character_user_id, limit=3
            )
            context["proactive_forbidden_messages"] = proactive_forbidden_messages
            if proactive_forbidden_messages:
                logger.info("[FUTURE] 检测到角色最近消息，已添加防重复提示")

            input_message_str = (
                f"[系统主动话题(这是我们要主动发给用户的话)] {future_action}"
            )

            logger.info(
                f"[FUTURE] 开始处理主动消息: {future_action} (proactive_times={future_proactive_times})"
            )
            resp_messages, context, _, is_content_blocked = await handle_message(
                context=context,
                input_message_str=input_message_str,
                message_source="future",
                metadata={
                    "action": future_action,
                    "proactive_times": future_proactive_times,
                },
                check_new_message=False,
                worker_tag="[FUTURE]",
                lock_id=lock,
                conversation_id=conversation_id,
            )

            if is_content_blocked:
                logger.warning("[FUTURE] 内容安全审核失败，跳过主动消息处理")
            else:
                logger.info(
                    f"[FUTURE] 主动消息处理完成，发送 {len(resp_messages)} 条消息"
                )

                conversation = context["conversation"]
                for resp_message in resp_messages:
                    conversation["conversation_info"]["chat_history"].append(
                        resp_message
                    )

                if (
                    len(conversation["conversation_info"]["chat_history"])
                    > max_conversation_round
                ):
                    conversation["conversation_info"]["chat_history"] = (
                        conversation["conversation_info"]["chat_history"][
                            -max_conversation_round:
                        ]
                    )

                mongo.update_one(
                    "conversations",
                    {"_id": conversation["_id"]},
                    {
                        "$set": {
                            "conversation_info.chat_history": conversation[
                                "conversation_info"
                            ].get("chat_history", []),
                            "conversation_info.photo_history": conversation[
                                "conversation_info"
                            ].get("photo_history", []),
                        }
                    },
                )

                relation_update = {
                    k: v for k, v in context["relation"].items() if k != "_id"
                }
                mongo.replace_one(
                    "relations",
                    query={
                        "uid": context["relation"]["uid"],
                        "cid": context["relation"]["cid"],
                    },
                    update=relation_update,
                )

        except Exception as e:
            logger.error(f"[FUTURE] handle_message failed: {e}")
            logger.error(traceback.format_exc())

        if original_future_timestamp:
            mongo.update_one(
                "conversations",
                {
                    "_id": conversation["_id"],
                    "conversation_info.future.timestamp": original_future_timestamp,
                },
                {"$set": {"conversation_info.future": {}}},
            )
        else:
            mongo.update_one(
                "conversations",
                {"_id": conversation["_id"]},
                {"$set": {"conversation_info.future": {}}},
            )

    except Exception:
        logger.error(traceback.format_exc())
        if conversation and original_future_timestamp:
            mongo.update_one(
                "conversations",
                {
                    "_id": conversation["_id"],
                    "conversation_info.future.timestamp": original_future_timestamp,
                    "conversation_info.future.status": "processing",
                },
                {"$set": {"conversation_info.future": {}}},
            )
            logger.info(
                f"[FUTURE] 异常后清除 processing 状态: conversation_id={conversation_id}"
            )
    finally:
        if conversation_id and lock:
            try:
                released, reason = lock_manager.release_lock_safe(
                    "conversation", conversation_id, lock
                )
                if not released:
                    logger.warning(f"[FUTURE] 锁释放异常: {reason}")
            except Exception as release_err:
                logger.error(f"释放锁失败: {release_err}")


_REMINDER_GROUP_TOLERANCE = 180


def _group_reminders_by_time(
    reminders: list, tolerance: int = _REMINDER_GROUP_TOLERANCE
) -> dict:
    """
    按会话和触发时间分组提醒，将相近时间的提醒合并处理。

    避免在创建时合并不同类型（重复/非重复）的提醒，
    改为在触发时分组，处理完成后各自独立更新生命周期。

    分组方式：使用滑动窗口，从最早提醒的触发时间开始，
    将 tolerance 范围内的所有提醒归入同一组。

    例如 tolerance=300 时：
    - 提醒A: 8:03:00 → 窗口 8:03:00 - 8:07:59

    Args:
        reminders: 待触发的提醒列表
        tolerance: 滑动窗口大小（秒），默认300秒（5分钟）

    Returns:
        dict: {(conversation_id, anchor_time): [reminder1, reminder2, ...]}
    """
    by_conversation: dict[str, list] = {}
    for reminder in reminders:
        conv_id = reminder.get("conversation_id")
        if conv_id not in by_conversation:
            by_conversation[conv_id] = []
        by_conversation[conv_id].append(reminder)

    groups = {}
    for conv_id, conv_reminders in by_conversation.items():
        conv_reminders.sort(key=lambda r: r.get("next_trigger_time", 0))

        remaining = conv_reminders[:]
        while remaining:
            anchor = remaining[0]
            anchor_time = anchor.get("next_trigger_time", 0)
            window_end = anchor_time + tolerance

            group = []
            next_remaining = []
            for r in remaining:
                t = r.get("next_trigger_time", 0)
                if t < window_end:
                    group.append(r)
                else:
                    next_remaining.append(r)

            key = (conv_id, anchor_time)
            groups[key] = group
            remaining = next_remaining

    return groups


def _due_reminder_groups(grouped: dict, now: int) -> list:
    """Return only reminder members whose own trigger time is due.

    A lookahead query may place a future reminder in the same tolerance group as
    a due reminder.  Returning the entire group would generate and complete the
    future reminder early, so due-ness is enforced per reminder here.
    """
    due_groups = []
    for key, reminder_group in grouped.items():
        due_reminders = [
            reminder
            for reminder in reminder_group
            if reminder.get("next_trigger_time", 0) <= now
        ]
        if due_reminders:
            due_groups.append((key, due_reminders))
    return due_groups


async def handle_pending_reminders():
    """
    处理已经到达触发时间的提醒任务。

    使用 handle_message 复用完整的 Phase 1 → 2 → 3 流程。
    已经到期且处于同一时间桶内的提醒会被分组合并为单条消息，
    但每个提醒的生命周期（重复/非重复）独立管理。

    不预取未来提醒。即使调用方传入了前瞻数据，
    _due_reminder_groups 也会再次按单条提醒过滤，避免提前触发或完成。
    """
    from dao.reminder_dao import ReminderDAO

    reminder_dao = ReminderDAO()
    _lock = None

    try:
        now = int(time.time())
        excluded_convs: List[str] = [
            cid
            for cid, ts_failed in list(_lock_cooldown_cache.items())
            if now - ts_failed < LOCK_COOLDOWN_SECONDS
        ]
        try:
            from entity.message import get_locked_conversation_ids

            for cid in get_locked_conversation_ids():
                if cid not in excluded_convs:
                    excluded_convs.append(cid)
        except Exception:
            pass
        reminders = reminder_dao.find_pending_reminders(
            now, exclude_conversation_ids=excluded_convs or None
        )

        if len(reminders) == 0:
            return

        grouped = _group_reminders_by_time(reminders)
        due_groups = _due_reminder_groups(grouped, now)
        if not due_groups:
            return

        due_reminders = [
            reminder
            for _key, reminder_group in due_groups
            for reminder in reminder_group
        ]

        all_in_cooldown = True
        for reminder in due_reminders:
            conversation_id = reminder.get("conversation_id")
            if conversation_id:
                last_failed = _lock_cooldown_cache.get(conversation_id, 0)
                if time.time() - last_failed >= LOCK_COOLDOWN_SECONDS:
                    all_in_cooldown = False
                    break

        if not all_in_cooldown:
            logger.info(f"发现 {len(due_reminders)} 个到期提醒")

        for (conv_id, _time_bucket), reminder_group in due_groups:
            if len(reminder_group) == 1:
                await _process_single_reminder(reminder_group[0], now, reminder_dao)
            else:
                await _process_reminder_group(reminder_group, now, reminder_dao)

    except Exception:
        logger.error(f"提醒处理异常: {traceback.format_exc()}")
    finally:
        reminder_dao.close()


async def _process_single_reminder(reminder: dict, now: int, reminder_dao) -> None:
    """处理单个提醒项

    Args:
        reminder: 提醒文档
        now: 当前时间戳
        reminder_dao: 提醒DAO实例
    """
    conversation_id = None
    lock = None

    try:
        conversation_id = reminder["conversation_id"]

        lock = await _acquire_reminder_lock(conversation_id)
        if lock is None:
            return

        conversation, user, character = await _get_reminder_context(
            conversation_id, reminder
        )
        if not all([conversation, user, character]):
            logger.warning(
                f"[REMINDER] Context fetch failed for reminder {reminder.get('reminder_id')}, "
                "recording delivery failure (not completed)"
            )
            reminder_dao.record_delivery_failure(
                reminder["reminder_id"], "missing_context"
            )
            return

        await _handle_reminder_message(
            reminder, user, character, conversation, lock, conversation_id
        )

    except Exception:
        logger.error(f"处理提醒失败: {traceback.format_exc()}")
    finally:
        if lock and conversation_id:
            released, reason = lock_manager.release_lock_safe(
                "conversation", conversation_id, lock
            )
            if not released:
                logger.warning(f"[REMINDER] 锁释放异常: {reason}")


async def _process_reminder_group(reminder_group: list, now: int, reminder_dao) -> None:
    """处理同一时间触发的多个提醒（合并为单条消息）

    Args:
        reminder_group: 同一时间触发的提醒列表
        now: 当前时间戳
        reminder_dao: 提醒DAO实例
    """
    conversation_id = None
    lock = None

    valid_reminders = [
        reminder
        for reminder in reminder_group
        if reminder.get("next_trigger_time", 0) <= now
    ]

    if not valid_reminders:
        return

    try:
        conversation_id = valid_reminders[0]["conversation_id"]

        lock = await _acquire_reminder_lock(conversation_id)
        if lock is None:
            return

        conversation, user, character = await _get_reminder_context(
            conversation_id, valid_reminders[0]
        )
        if not all([conversation, user, character]):
            logger.info(
                f"[REMINDER] Context fetch failed for reminder group, "
                "marking all as completed to prevent infinite retries"
            )
            for reminder in valid_reminders:
                reminder_dao.complete_reminder(reminder["reminder_id"])
            return

        await _handle_reminder_group_message(
            valid_reminders, user, character, conversation, lock, conversation_id
        )

    except Exception:
        logger.error(f"处理提醒组失败: {traceback.format_exc()}")
    finally:
        if lock and conversation_id:
            released, reason = lock_manager.release_lock_safe(
                "conversation", conversation_id, lock
            )
            if not released:
                logger.warning(f"[REMINDER] 锁释放异常: {reason}")


async def _acquire_reminder_lock(conversation_id: str):
    """获取提醒处理锁

    Args:
        conversation_id: 会话ID

    Returns:
        lock object or None if failed
    """
    now_time = time.time()
    last_failed = _lock_cooldown_cache.get(conversation_id, 0)
    if now_time - last_failed < LOCK_COOLDOWN_SECONDS:
        return None

    lock = await lock_manager.acquire_lock_async(
        "conversation", conversation_id, timeout=120, max_wait=1
    )
    if lock is None:
        _lock_cooldown_cache[conversation_id] = now_time
        logger.info(
            f"[REMINDER] 获取锁失败，进入 {LOCK_COOLDOWN_SECONDS}s 冷却期: conversation_id={conversation_id}"
        )
        return None

    _lock_cooldown_cache.pop(conversation_id, None)
    return lock


async def _get_reminder_context(conversation_id: str, reminder: dict):
    """获取提醒处理所需的上下文信息

    Args:
        conversation_id: 会话ID
        reminder: 提醒文档

    Returns:
        tuple: (conversation, user, character) or (None, None, None) if failed
    """
    conversation = conversation_dao.get_conversation_by_id(conversation_id)
    if not conversation:
        logger.warning(
            f"[REMINDER] Conversation not found: {conversation_id}, "
            f"reminder_id={reminder.get('reminder_id')}, will mark as completed"
        )
        return None, None, None

    user = user_dao.get_user_by_id(reminder["user_id"])
    character = user_dao.get_user_by_id(reminder["character_id"])
    if not user or not character:
        logger.warning(
            f"[REMINDER] User or character not found, "
            f"reminder_id={reminder.get('reminder_id')}, will mark as completed"
        )
        return None, None, None

    return conversation, user, character


async def _handle_reminder_message(
    reminder: dict, user, character, conversation, lock, conversation_id
):
    """处理提醒消息的发送和后续逻辑

    Args:
        reminder: 提醒文档
        user: 用户信息
        character: 角色信息
        conversation: 会话信息
        lock: 锁对象
        conversation_id: 会话ID
    """
    from agent.runner.agent_handler import handle_message
    from agent.runner.context import context_prepare

    try:
        reminder_title = reminder.get("title", "提醒")
        input_message_str = f"[系统提醒触发] {reminder_title}"

        context = context_prepare(user, character, conversation)

        logger.info(f"[REMINDER] 开始处理提醒: {reminder_title}")
        _turn_end = {"outcome": "error", "msgs": 0, "reason": ""}
        try:
            resp_messages, context, _, is_content_blocked = await handle_message(
                context=context,
                input_message_str=input_message_str,
                message_source="reminder",
                metadata=_with_delivery_facts(
                    {
                        "reminder_id": reminder["reminder_id"],
                        "title": reminder_title,
                    },
                    [reminder],
                ),
                check_new_message=False,
                worker_tag="[REMINDER]",
                lock_id=lock,
                conversation_id=conversation_id,
            )
            if is_content_blocked:
                _turn_end.update(outcome="delivered", reason="content_blocked")
            elif resp_messages:
                _turn_end.update(outcome="delivered", msgs=len(resp_messages))
            else:
                _turn_end.update(outcome="empty_generation")
        except Exception as turn_err:
            _turn_end.update(outcome="error", reason=type(turn_err).__name__)
            raise
        finally:
            import json as _json

            logger.info(
                "[TurnEnd] %s",
                _json.dumps(
                    {
                        "turn_key": str(context.get("logical_turn_key") or ""),
                        "attempt": 1,
                        "outcome": _turn_end["outcome"],
                        "msgs_delivered": _turn_end["msgs"],
                        "reason": _turn_end["reason"],
                    },
                    ensure_ascii=False,
                ),
            )

        if is_content_blocked:
            logger.warning("[REMINDER] 内容安全审核失败，记录失败并退避")
            _record_reminder_failures([reminder], "content_blocked")
            return

        if not resp_messages:
            logger.warning(
                "[REMINDER] 提醒未产出可发送消息，记录失败并退避: reminder_id=%s",
                reminder.get("reminder_id"),
            )
            _record_reminder_failures([reminder], "empty_response")
            return

        logger.info(f"[REMINDER] 提醒处理完成，发送 {len(resp_messages)} 条消息")

        from agent.runner.reminder_settlement import settle_or_await_reminders

        settle_or_await_reminders(
            [reminder],
            resp_messages,
            conversation_id,
            complete_fn=_handle_reminder_completion,
        )

        try:
            conversation = context["conversation"]
            for resp_message in resp_messages:
                conversation["conversation_info"]["chat_history"].append(resp_message)

            if (
                len(conversation["conversation_info"]["chat_history"])
                > max_conversation_round
            ):
                conversation["conversation_info"]["chat_history"] = conversation[
                    "conversation_info"
                ]["chat_history"][-max_conversation_round:]

            conversation_dao.update_conversation_info(
                conversation_id, conversation["conversation_info"]
            )

            relation_update = {
                k: v for k, v in context["relation"].items() if k != "_id"
            }
            mongo.replace_one(
                "relations",
                query={
                    "uid": context["relation"]["uid"],
                    "cid": context["relation"]["cid"],
                },
                update=relation_update,
            )
        except Exception as update_err:
            logger.warning(
                f"[REMINDER] 会话/关系更新失败（提醒状态已更新）: {update_err}"
            )

    except Exception as e:
        logger.error(f"[REMINDER] handle_message failed: {e}")
        logger.error(traceback.format_exc())
        _record_reminder_failures([reminder], f"exception:{type(e).__name__}")


async def _handle_reminder_group_message(
    reminders: list, user, character, conversation, lock, conversation_id
):
    """处理合并的提醒消息（多个提醒合并为单条消息发送）

    Args:
        reminders: 提醒列表（已按触发时间排序）
        user: 用户信息
        character: 角色信息
        conversation: 会话信息
        lock: 锁对象
        conversation_id: 会话ID
    """
    from agent.runner.agent_handler import handle_message
    from agent.runner.context import context_prepare

    try:
        now = int(time.time())

        sorted_reminders = sorted(
            reminders, key=lambda r: r.get("next_trigger_time", 0)
        )

        combined_titles = []
        combined_items = []
        for i, reminder in enumerate(sorted_reminders, 1):
            title = reminder.get("title", "提醒")
            trigger_time = reminder.get("next_trigger_time", now)

            combined_titles.append(title)

            diff_seconds = trigger_time - now
            if diff_seconds <= 0:
                time_desc = "现在"
            elif diff_seconds < 60:
                time_desc = f"{diff_seconds}秒后"
            else:
                minutes = diff_seconds // 60
                time_desc = f"{minutes}分钟后"

            combined_items.append(f"{i}. {title}（{time_desc}）")

        combined_title = "；".join(combined_titles)
        combined_content = "\n".join(combined_items)
        input_message_str = (
            f"[系统提醒触发-多条合并] 按顺序提醒用户：\n{combined_content}"
        )

        context = context_prepare(user, character, conversation)

        logger.info(
            f"[REMINDER] 开始处理合并提醒 ({len(reminders)} 个): {combined_title}"
        )
        resp_messages, context, _, is_content_blocked = await handle_message(
            context=context,
            input_message_str=input_message_str,
            message_source="reminder",
            metadata=_with_delivery_facts(
                {
                    "reminder_ids": [r["reminder_id"] for r in sorted_reminders],
                    "title": combined_title,
                    "titles": combined_titles,
                    "combined_title": combined_title,
                    "is_grouped": True,
                },
                sorted_reminders,
            ),
            check_new_message=False,
            worker_tag="[REMINDER]",
            lock_id=lock,
            conversation_id=conversation_id,
        )

        if is_content_blocked:
            logger.warning("[REMINDER] 内容安全审核失败，记录失败并退避")
            _record_reminder_failures(sorted_reminders, "content_blocked")
            return

        if not resp_messages:
            logger.warning(
                "[REMINDER] 合并提醒未产出可发送消息，记录失败并退避: count=%d",
                len(sorted_reminders),
            )
            _record_reminder_failures(sorted_reminders, "empty_response")
            return

        logger.info(f"[REMINDER] 合并提醒处理完成，发送 {len(resp_messages)} 条消息")

        from agent.runner.reminder_settlement import settle_or_await_reminders

        settle_or_await_reminders(
            sorted_reminders,
            resp_messages,
            conversation_id,
            complete_fn=_handle_reminder_completion,
        )

        try:
            conversation = context["conversation"]
            for resp_message in resp_messages:
                conversation["conversation_info"]["chat_history"].append(resp_message)

            if (
                len(conversation["conversation_info"]["chat_history"])
                > max_conversation_round
            ):
                conversation["conversation_info"]["chat_history"] = conversation[
                    "conversation_info"
                ]["chat_history"][-max_conversation_round:]

            conversation_dao.update_conversation_info(
                conversation_id, conversation["conversation_info"]
            )

            relation_update = {
                k: v for k, v in context["relation"].items() if k != "_id"
            }
            mongo.replace_one(
                "relations",
                query={
                    "uid": context["relation"]["uid"],
                    "cid": context["relation"]["cid"],
                },
                update=relation_update,
            )
        except Exception as update_err:
            logger.warning(
                f"[REMINDER] 会话/关系更新失败（提醒状态已更新）: {update_err}"
            )

    except Exception as e:
        logger.error(f"[REMINDER] handle_message failed for group: {e}")
        logger.error(traceback.format_exc())
        _record_reminder_failures(reminders, f"exception:{type(e).__name__}")


def _record_reminder_failures(reminders: list, reason: str) -> None:
    from dao.reminder_dao import ReminderDAO

    reminder_dao = ReminderDAO()
    try:
        for rem in reminders:
            rid = str(rem.get("reminder_id") or "")
            if rid:
                reminder_dao.record_delivery_failure(rid, reason)
    except Exception as exc:
        logger.warning(f"[REMINDER] record_delivery_failure 失败: {exc}")
    finally:
        reminder_dao.close()


def _handle_reminder_completion(reminder: dict, conversation_id: str) -> bool:
    from dao.reminder_dao import ReminderDAO
    from util.rrule_util import compute_next_occurrences

    next_trigger_time = None
    if reminder.get("rrule") and reminder.get("dtstart"):
        after_ts = max(int(reminder["next_trigger_time"]), int(time.time()))
        next_times = compute_next_occurrences(
            str(reminder["dtstart"]),
            reminder.get("timezone"),
            str(reminder["rrule"]),
            after_ts=after_ts,
            count=1,
        )
        if next_times:
            next_trigger_time = next_times[0]

    reminder_dao = ReminderDAO()
    try:
        return reminder_dao.complete_dispatch(
            reminder["reminder_id"], reminder["pending_output_ids"], next_trigger_time
        )
    finally:
        reminder_dao.close()
