# -*- coding: utf-8 -*-
"""WhatsApp 入口：StandardMessage → inputmessages。

对照 `connector/ecloud/ecloud_input.py` 的同一条路：
解析角色 → 解析/新建用户 → 去重 → 落库 → 发 Redis 事件。

差别在角色怎么找：ecloud 的 webhook 带着机器人自己的 wxid（`data.toUser`），
Evolution 的 messages.upsert 里 `key.remoteJid` 是**对方**，机器人自己的号
只存在于 instance 里。所以这里按 `default_character_alias` 找角色，再要求
它挂着 `platforms.whatsapp` —— 缺了就在入口拒收，而不是让消息躺到
MessageAcquirer 那里被静默丢掉（message_processor.py:329）。
"""

import asyncio
import time
from typing import Any, Callable, Dict, Optional

from conf.config import CONF
from connector.channel.types import MessageType, StandardMessage
from connector.whatsapp.whatsapp_message import (
    SUPPORTED_INBOUND_TYPES,
    jid_to_number,
    std_to_inputmessage,
)
from util.log_util import get_logger

logger = get_logger(__name__)


def _default_publish(event: Dict[str, Any]) -> None:
    """把新消息事件推到 Redis Stream。

    queue_mode 默认就是 "poll"（message_processor.py:668），大多数部署
    没有 Redis。这时候连都不要连——每条消息试连一次再降级，会在日志里
    刷一行 warning，把"配置本来就这样"渲染成"每条消息都出错"。
    """
    if CONF.get("queue_mode", "poll") != "redis":
        return
    _publish_via_redis(event)


def _publish_via_redis(event: Dict[str, Any]) -> None:
    try:
        import redis  # type: ignore
    except ImportError:
        return

    from util.redis_client import RedisClient
    from util.redis_stream import publish_input_event

    try:
        conf = RedisClient.from_config()
        client = redis.Redis(host=conf.host, port=conf.port, db=conf.db)
        publish_input_event(
            client,
            event["message_id"],
            event["platform"],
            event["timestamp"],
            stream_key=conf.stream_key,
        )
    except Exception as exc:  # pragma: no cover - 降级路径
        logger.warning(f"WhatsApp 消息事件推送失败，回退轮询: {exc}")


class WhatsAppIngestor:
    """把 WhatsApp 标准消息接进 inputmessages。"""

    def __init__(
        self,
        user_dao=None,
        mongo=None,
        publish: Optional[Callable[[Dict[str, Any]], None]] = None,
        character_alias: Optional[str] = None,
        image_describer=None,
        voice_transcriber=None,
    ):
        if user_dao is None:
            from dao.user_dao import UserDAO

            user_dao = UserDAO()
        if mongo is None:
            from dao.mongo import MongoDBBase

            mongo = MongoDBBase()

        self.user_dao = user_dao
        self.mongo = mongo
        self.publish = publish if publish is not None else _default_publish
        self.character_alias = character_alias or CONF.get(
            "default_character_alias", "coke"
        )
        self.image_describer = image_describer
        self.voice_transcriber = voice_transcriber

    async def ingest(self, std_msg: StandardMessage) -> Optional[str]:
        """处理一条入站消息。

        Returns:
            插入的 inputmessages id；被跳过时返回 None。
        """
        if std_msg.message_type not in SUPPORTED_INBOUND_TYPES:
            logger.info(
                f"WhatsApp 暂不支持的消息类型，忽略: {std_msg.message_type.value}"
            )
            return None

        if not (std_msg.content or "").strip():
            logger.info("WhatsApp 空消息，忽略")
            return None

        character = await asyncio.to_thread(self._resolve_character)
        if character is None:
            return None

        content, extra_metadata = await self._resolve_content(std_msg)
        if content is None:
            return None

        uid = await asyncio.to_thread(self._resolve_or_create_user, std_msg, character)
        if uid is None:
            return None

        doc = std_to_inputmessage(
            std_msg,
            from_user_id=uid,
            to_user_id=str(character["_id"]),
        )
        doc["message"] = content
        doc["metadata"].update(extra_metadata)

        if await asyncio.to_thread(self._is_duplicate, doc):
            logger.info(f"WhatsApp 重复消息，跳过: {std_msg.message_id}")
            return None

        inserted_id = await asyncio.to_thread(
            self.mongo.insert_one, "inputmessages", doc
        )
        logger.info(f"WhatsApp 消息已保存: from={std_msg.from_user}, id={inserted_id}")

        await asyncio.to_thread(
            self.publish,
            {
                "message_id": inserted_id,
                "platform": "whatsapp",
                "timestamp": int(doc.get("input_timestamp") or time.time()),
            },
        )
        return inserted_id


    async def _resolve_content(
        self, std_msg: StandardMessage
    ) -> tuple[Optional[str], Dict[str, Any]]:
        """落进 `message` 字段的文本，以及要补进 metadata 的字段。

        返回 (None, {}) 表示这条消息不该入库。
        """
        handlers = {
            MessageType.IMAGE: (self.image_describer, "视觉模型（ARK_API_KEY?）"),
            MessageType.VOICE: (self.voice_transcriber, "语音识别（ffmpeg?）"),
        }
        if std_msg.message_type not in handlers:
            return std_msg.content, {}

        handler, what = handlers[std_msg.message_type]
        if handler is None:
            logger.warning(
                f"WhatsApp 收到 {std_msg.message_type.value} 但未配置{what}，"
                "丢弃该消息"
            )
            return None, {}

        return await handler.describe(std_msg)

    def _resolve_character(self) -> Optional[Dict[str, Any]]:
        characters = self.user_dao.find_characters({"name": self.character_alias})
        if not characters:
            logger.error(
                f"WhatsApp 入口找不到角色 {self.character_alias!r}，消息丢弃。"
                " 请检查 conf/config.json 的 default_character_alias"
            )
            return None

        character = characters[0]
        if "whatsapp" not in (character.get("platforms") or {}):
            logger.error(
                f"角色 {self.character_alias!r} 缺少 platforms.whatsapp，"
                " WhatsApp 消息无法被 worker 取件，入口直接拒收。"
                " 请运行 scripts/whatsapp_bind_character.py 绑定"
            )
            return None
        return character

    def _resolve_or_create_user(
        self, std_msg: StandardMessage, character: Dict[str, Any]
    ) -> Optional[str]:
        jid = std_msg.from_user
        push_name = (
            std_msg.metadata.get("pushName") or std_msg.metadata.get("push_name") or ""
        )
        users = self.user_dao.find_users({"platforms.whatsapp.id": jid})
        if users:
            self._backfill_nickname(users[0], push_name)
            return str(users[0]["_id"])

        number = jid_to_number(jid)
        logger.info(f"WhatsApp 新用户，建档: {jid}")

        return str(
            self.user_dao.create_user(
                {
                    "is_character": False,
                    "name": push_name or number,
                    "platforms": {
                        "whatsapp": {
                            "id": jid,
                            "account": number,
                            "nickname": push_name,
                        },
                    },
                    "status": "normal",
                    "user_info": {},
                }
            )
        )

    def _backfill_nickname(self, user: Dict[str, Any], push_name: str) -> None:
        """昵称为空时补上 WhatsApp 显示名。

        昵称本来只在建档时写一次，所以 2026-08-25 之前那个
        "pushName 在适配器和入口之间丢了" 的 bug 期间建的用户，会**永远**
        顶着手机号当名字——光修代码自愈不了。

        只在空的时候写：用户可能被人工改过名字，不能拿 pushName 盖掉。
        """
        if not push_name:
            return
        existing = (user.get("platforms") or {}).get("whatsapp") or {}
        if existing.get("nickname"):
            return

        uid = str(user["_id"])
        logger.info(f"WhatsApp 补写昵称: {uid} → {push_name!r}")
        try:
            self.user_dao.update_user(
                uid,
                {"platforms.whatsapp.nickname": push_name, "name": push_name},
            )
        except Exception as exc:  # pragma: no cover - 补写失败不该拦消息
            logger.warning(f"WhatsApp 昵称补写失败（不影响收消息）: {exc}")

    def _is_duplicate(self, doc: Dict[str, Any]) -> bool:
        new_msg_id = (doc.get("metadata") or {}).get("new_msg_id")
        if not new_msg_id:
            return False
        return (
            self.mongo.find_one("inputmessages", {"metadata.new_msg_id": new_msg_id})
            is not None
        )
