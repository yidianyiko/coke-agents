# -*- coding: utf-8 -*-
"""
Message Processor-消息处理器模块

从 agent_handler.py 重构抽取，职责单一化.

职责划分：
- MessageAcquirer: 消息获取与锁管理
- MessageDispatcher: 消息分发与预处理
- MessageFinalizer: 后处理与状态更新

Requirements: 重构 create_handler，降低复杂度
"""

import random
import time
import traceback
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from agent.runner.access_gate import AccessGate
from conf.config import CONF
from dao.conversation_dao import ConversationDAO
from dao.lock import MongoDBLockManager
from dao.mongo import MongoDBBase
from dao.user_dao import UserDAO
from entity.message import (
    get_locked_conversation_ids,
    increment_retry_count,
    increment_rollback_count,
    read_all_inputmessages,
    read_top_inputmessages,
    save_inputmessage,
    set_hold_status,
    update_message_status_safe,
)
from util.log_util import get_logger
from util.message_log_util import (
    format_std_messages_for_log,
    should_log_message_content,
)

logger = get_logger(__name__)

MAX_HANDLE_AGE = 3600 * 12
MAX_RETRIES = 3
MAX_ROLLBACK = 4
LOCK_TIMEOUT = 180




@dataclass
class MessageContext:
    """消息处理上下文"""

    user: Optional[Dict] = None
    character: Optional[Dict] = None
    conversation: Optional[Dict] = None
    conversation_id: Optional[str] = None
    lock_id: Optional[str] = None
    input_messages: List[Dict] = field(default_factory=list)
    context: Optional[Dict] = None

    @property
    def has_lock(self) -> bool:
        return self.lock_id is not None




class MessageAcquirer:
    """
    消息获取器

    职责：
    1. 获取待处理消息
    2. 验证用户/角色
    3. 获取分布式锁
    """

    def __init__(self, worker_tag: str):
        self.worker_tag = worker_tag
        self.user_dao = UserDAO()
        self.conversation_dao = ConversationDAO()
        self.lock_manager = MongoDBLockManager()
        self.mongo = MongoDBBase()

        self.target_user_alias = CONF.get("default_character_alias", "coke")
        _characters_conf = (
            CONF.get("characters") or (CONF.get("aliyun") or {}).get("characters") or {}
        )
        self.target_wechat_id = _characters_conf.get(self.target_user_alias)

    def acquire(self) -> Optional[MessageContext]:
        """
        获取一个可处理的消息上下文

        Returns:
            MessageContext 或 None（无可处理消息）
        """
        characters = self.user_dao.find_characters({"name": self.target_user_alias})
        if len(characters) == 0 and self.target_wechat_id:
            characters = self.user_dao.find_characters(
                {"platforms.wechat.id": self.target_wechat_id}
            )

        if len(characters) == 0:
            logger.debug(f"{self.worker_tag} 未找到目标角色: {self.target_user_alias}")
            return None

        target_user_id = str(characters[0]["_id"])

        top_messages = read_top_inputmessages(
            to_user=target_user_id,
            status="pending",
            platform=None,
            limit=16,
            max_handle_age=MAX_HANDLE_AGE,
        )
        if len(top_messages) == 0:
            return None


        locked_conversation_ids = get_locked_conversation_ids()

        random.shuffle(top_messages)

        for top_message in top_messages:
            msg_ctx = self._try_acquire_message(top_message, locked_conversation_ids)
            if msg_ctx is not None:
                return msg_ctx

        return None

    def _try_acquire_message(
        self, top_message: Dict, locked_conversation_ids: set
    ) -> Optional[MessageContext]:
        """尝试获取单条消息的处理权"""

        retry_count = top_message.get("retry_count", 0)
        if retry_count >= MAX_RETRIES:
            logger.warning(
                f"{self.worker_tag} 消息达到最大重试次数({MAX_RETRIES})，标记为 failed: {top_message['_id']}"
            )
            update_message_status_safe(top_message["_id"], "failed", "pending")
            return None

        user = self.user_dao.get_user_by_id(top_message["from_user"])
        character = self.user_dao.get_user_by_id(top_message["to_user"])

        if user is None or character is None:
            logger.warning(
                f"{self.worker_tag} 用户或角色不存在，跳过: {top_message['from_user']}"
            )
            top_message["status"] = "failed"
            top_message["error"] = "user_not_found"
            save_inputmessage(top_message)
            return None

        platform = top_message.get("platform")
        if not platform:
            logger.error(
                f"{self.worker_tag} 消息缺少 platform 字段: {top_message.get('_id')}"
            )
            top_message["status"] = "failed"
            top_message["error"] = "missing_platform_in_message"
            save_inputmessage(top_message)
            return None

        if not self._validate_platform(user, character, top_message, platform):
            return None

        chatroom_name = top_message.get("chatroom_name")
        if chatroom_name:
            conversation_id, _ = self.conversation_dao.get_or_create_group_conversation(
                platform=platform,
                chatroom_name=chatroom_name,
                initial_talkers=[
                    {
                        "id": user["platforms"][platform]["id"],
                        "nickname": user["platforms"][platform]["nickname"],
                    },
                    {
                        "id": character["platforms"][platform]["id"],
                        "nickname": character["platforms"][platform]["nickname"],
                    },
                ],
            )
        else:
            conversation_id, _ = (
                self.conversation_dao.get_or_create_private_conversation(
                    platform=platform,
                    user_id1=user["platforms"][platform]["id"],
                    nickname1=user["platforms"][platform]["nickname"],
                    user_id2=character["platforms"][platform]["id"],
                    nickname2=character["platforms"][platform]["nickname"],
                )
            )

        if conversation_id in locked_conversation_ids:
            return None

        lock_id = self.lock_manager.acquire_lock(
            "conversation", conversation_id, timeout=LOCK_TIMEOUT, max_wait=0.1
        )
        if lock_id is None:
            logger.debug(f"{self.worker_tag} 锁获取失败: {conversation_id}")
            return None

        logger.info(
            f"{self.worker_tag} 获取锁成功: {top_message['from_user'][-6:]}, lock_id={lock_id}"
        )

        self._release_queued_outputs(top_message)

        conversation = self.conversation_dao.get_conversation_by_id(conversation_id)

        input_messages = read_all_inputmessages(
            str(user["_id"]),
            str(character["_id"]),
            platform,
            "pending",
            chatroom_name=chatroom_name,
            scope_chatroom=True,
            min_timestamp=int(time.time()) - MAX_HANDLE_AGE,
        )

        if should_log_message_content():
            logger.info(
                f"{self.worker_tag} 待处理消息: conversation_id={conversation_id}, "
                f"platform={platform}, count={len(input_messages)}; "
                f"{format_std_messages_for_log(input_messages)}"
            )

        return MessageContext(
            user=user,
            character=character,
            conversation=conversation,
            conversation_id=conversation_id,
            lock_id=lock_id,
            input_messages=input_messages,
        )

    def _release_queued_outputs(self, top_message: Dict) -> None:
        """把这个会话里还压着的输出立刻放行（她已经开口了）。"""
        try:
            now = int(time.time())
            released = self.mongo.update_many(
                "outputmessages",
                {
                    "from_user": top_message.get("to_user"),
                    "to_user": top_message.get("from_user"),
                    "status": "pending",
                    "expect_output_timestamp": {"$gt": now},
                },
                {"$set": {"expect_output_timestamp": now}},
            )
            if released:
                logger.info(
                    "%s [ReleaseQueued] 她开口了，放行还压着的 %d 条",
                    self.worker_tag, released,
                )
        except Exception as exc:
            logger.warning(
                "%s [ReleaseQueued] 放行失败（不影响本轮）: %s",
                self.worker_tag, type(exc).__name__,
            )

    def _validate_platform(
        self, user: Dict, character: Dict, top_message: Dict, platform: str
    ) -> bool:
        """验证 platform 字段"""
        if platform not in user.get("platforms", {}):
            logger.error(
                f"{self.worker_tag} 用户缺少 platforms.{platform} 字段: "
                f"user_id={user.get('_id')}, user_name={user.get('name')}"
            )
            top_message["status"] = "failed"
            top_message["error"] = f"user_missing_platform:{platform}"
            save_inputmessage(top_message)
            return False

        if platform not in character.get("platforms", {}):
            logger.error(
                f"{self.worker_tag} 角色缺少 platforms.{platform} 字段: "
                f"character_id={character.get('_id')}, character_name={character.get('name')}"
            )
            top_message["status"] = "failed"
            top_message["error"] = f"character_missing_platform:{platform}"
            save_inputmessage(top_message)
            return False

        return True

    def release_lock(self, msg_ctx: MessageContext, reason: str = ""):
        """释放锁"""
        if msg_ctx.has_lock:
            released, release_reason = self.lock_manager.release_lock_safe(
                "conversation", msg_ctx.conversation_id, msg_ctx.lock_id
            )
            if not released:
                logger.warning(
                    f"{self.worker_tag} 锁释放异常({reason}): {release_reason}"
                )
            else:
                logger.info(f"{self.worker_tag} 处理完成，释放锁")

    def renew_lock(self, msg_ctx: MessageContext):
        """续期锁"""
        if msg_ctx.has_lock:
            self.lock_manager.renew_lock(
                "conversation",
                msg_ctx.conversation_id,
                msg_ctx.lock_id,
                timeout=LOCK_TIMEOUT,
            )


class MessageDispatcher:
    """
    消息分发器

    职责：
    1. 构建处理上下文
    2. 判断消息类型并分发
    3. 处理特殊情况（访问门禁、繁忙）
    """


    def __init__(self, worker_tag: str):
        self.worker_tag = worker_tag
        self.admin_user_id = CONF.get("admin_user_id", "")
        self.access_gate = AccessGate()

    def dispatch(self, msg_ctx: MessageContext) -> Tuple[str, Optional[Dict]]:
        """
        分发消息到对应处理器

        Returns:
            (dispatch_type, extra_data)
           -("gate_denied", None): 门禁未通过
           -("gate_expired", None): 门禁已过期
           -("gate_success", {"expire_time": ...}): 门禁验证成功
           -("hold", None): 角色繁忙
           -("normal", None): 正常消息
        """
        context = msg_ctx.context
        input_messages = msg_ctx.input_messages

        all_texts = [str(m.get("message", "")) for m in input_messages]
        gate_result = self.access_gate.check(
            platform=context.get("platform", ""),
            user=context["user"],
            message=all_texts[0] if all_texts else "",
            admin_user_id=self.admin_user_id,
            messages=all_texts,
        )
        if gate_result:
            return gate_result

        if context["relation"]["character_info"].get("status", "空闲") not in ["空闲"]:
            logger.info(f"{self.worker_tag} hold message as character busy...")
            return ("hold", None)

        return ("normal", None)


class MessageFinalizer:
    """
    消息后处理器

    职责：
    1. 更新消息状态
    2. 保存对话历史
    3. 处理 rollback 逻辑
    """

    def __init__(self, worker_tag: str, max_conversation_round: int = 15):
        self.worker_tag = worker_tag
        self.max_conversation_round = max_conversation_round
        self.conversation_dao = ConversationDAO()
        self.mongo = MongoDBBase()

    def finalize_hold(self, msg_ctx: MessageContext):
        """处理 hold 状态"""
        for input_message in msg_ctx.input_messages:
            set_hold_status(input_message["_id"])

    def finalize_blocked(self, msg_ctx: MessageContext):
        """处理内容审核失败"""
        logger.warning(
            f"{self.worker_tag} 内容安全审核失败，标记 {len(msg_ctx.input_messages)} 条消息为 handled"
        )
        for input_message in msg_ctx.input_messages:
            update_message_status_safe(input_message["_id"], "handled", "pending")

    def finalize_rollback(
        self, msg_ctx: MessageContext, resp_messages: List[Dict]
    ) -> bool:
        """
        处理 rollback

        Rollback only retries the conversation workflow. It is not a database
        transaction and cannot undo reminder side effects that already
        completed. Those tools must therefore be idempotent and retain stable
        logical-turn provenance across a replay.

        Returns:
            bool: True 表示应该继续 rollback，False 表示强制完成
        """
        max_rollback_count = max(
            msg.get("rollback_count", 0) for msg in msg_ctx.input_messages
        )

        if max_rollback_count >= MAX_ROLLBACK:
            logger.warning(
                f"{self.worker_tag} 达到最大 rollback 次数({MAX_ROLLBACK})，强制完成处理"
            )
            return False

        logger.info(
            f"{self.worker_tag} [消息打断] rollback_count={max_rollback_count + 1}/{MAX_ROLLBACK}"
        )

        for input_message in msg_ctx.input_messages:
            increment_rollback_count(input_message["_id"])

        if resp_messages:
            self._record_partial_messages(msg_ctx, resp_messages)

        return True

    def _record_partial_messages(
        self, msg_ctx: MessageContext, resp_messages: List[Dict]
    ):
        """记录部分已发送的消息"""
        conversation = msg_ctx.context["conversation"]
        chat_history = conversation["conversation_info"]["chat_history"]

        for msg in resp_messages:
            if msg and msg not in chat_history:
                chat_history.append(msg)

        logger.info(
            f"{self.worker_tag} [消息打断] 已记录 {len(resp_messages)} 条已发送消息到对话历史"
        )

        self.conversation_dao.update_conversation_info(
            msg_ctx.conversation_id, conversation["conversation_info"]
        )

    def finalize_success(
        self,
        msg_ctx: MessageContext,
        resp_messages: List[Dict],
        store_messages_callback=None,
    ):
        """处理成功完成"""
        context = msg_ctx.context
        conversation = context["conversation"]

        for input_message in conversation["conversation_info"]["input_messages"]:
            conversation["conversation_info"]["chat_history"].append(input_message)
        conversation["conversation_info"]["input_messages"] = []

        for resp_message in resp_messages:
            conversation["conversation_info"]["chat_history"].append(resp_message)

        if (
            len(conversation["conversation_info"]["chat_history"])
            > self.max_conversation_round
        ):
            conversation["conversation_info"]["chat_history"] = conversation[
                "conversation_info"
            ]["chat_history"][-self.max_conversation_round :]

        self.conversation_dao.update_conversation_info(
            msg_ctx.conversation_id, conversation["conversation_info"]
        )

        if store_messages_callback:
            store_messages_callback(context, resp_messages)

        relation_update = {k: v for k, v in context["relation"].items() if k != "_id"}
        self.mongo.replace_one(
            "relations",
            query={
                "uid": context["relation"]["uid"],
                "cid": context["relation"]["cid"],
            },
            update=relation_update,
        )

        for input_message in msg_ctx.input_messages:
            success = update_message_status_safe(
                input_message["_id"], "handled", "pending"
            )
            if not success:
                logger.warning(
                    f"{self.worker_tag} 乐观锁更新失败: {input_message['_id']}"
                )

    def finalize_error(self, msg_ctx: MessageContext, error: Exception):
        """处理错误"""
        logger.error(f"{self.worker_tag} {traceback.format_exc()}")

        for input_message in msg_ctx.input_messages:
            retry_count = input_message.get("retry_count", 0) + 1
            if retry_count < MAX_RETRIES:
                increment_retry_count(input_message["_id"], str(error)[:500])
                logger.info(
                    f"{self.worker_tag} 消息重试计数: {input_message['_id']}, "
                    f"retry_count={retry_count}/{MAX_RETRIES}"
                )
            else:
                update_message_status_safe(input_message["_id"], "failed", "pending")
                logger.warning(
                    f"{self.worker_tag} 消息达到最大重试次数，标记为 failed: {input_message['_id']}"
                )


def consume_stream_batch(
    redis_client,
    mongo: MongoDBBase,
    group: str = "coke-workers",
    stream: str = "coke:input",
    consumer: str = "worker-1",
    count: int = 10,
    block_ms: int = 1000,
):
    entries = redis_client.xreadgroup(
        group, consumer, {stream: ">"}, count=count, block=block_ms
    )
    for _stream, messages in entries:
        for entry_id, data in messages:
            message_id = None
            if isinstance(data, dict):
                message_id = data.get(b"message_id", data.get("message_id"))
            if isinstance(message_id, bytes):
                message_id = message_id.decode()
            if message_id:
                mongo.find_one("inputmessages", {"_id": message_id})
            redis_client.xack(stream, group, entry_id)


def get_queue_mode() -> str:
    return CONF.get("queue_mode", "poll")
