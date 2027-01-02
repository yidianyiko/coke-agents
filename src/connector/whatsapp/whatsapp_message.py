# -*- coding: utf-8 -*-
"""StandardMessage ↔ Mongo 文档的纯转换（不碰库、不碰网络）。

字段名对齐 `connector/ecloud/ecloud_adapter.py` 里的同名转换：
MessageAcquirer 取件时要按 `platform` 反查 `user/character.platforms[platform]`
（message_processor.py:319、:329），形状对不上就是静默拒收。
"""

from typing import Any, Dict, Optional

from connector.channel.types import ChatType, MessageType, StandardMessage
from util.log_util import get_logger

SUPPORTED_INBOUND_TYPES = frozenset(
    {MessageType.TEXT, MessageType.IMAGE, MessageType.VOICE}
)

logger = get_logger(__name__)

_JID_SUFFIXES = ("@s.whatsapp.net", "@g.us", "@lid")


def jid_to_number(jid: Optional[str]) -> Optional[str]:
    """剥掉 WhatsApp JID 的域名后缀，留下 Evolution API 要的号码。

    Evolution 的 sendText 接受裸号码，也接受完整 JID；群聊必须用完整的
    `@g.us`。这个函数只用于私聊那一侧。
    """
    if not jid:
        return jid
    for suffix in _JID_SUFFIXES:
        if jid.endswith(suffix):
            return jid[: -len(suffix)]
    return jid


def std_to_inputmessage(
    std_msg: StandardMessage,
    from_user_id: str,
    to_user_id: str,
) -> Dict[str, Any]:
    """StandardMessage → inputmessages 文档。

    `metadata.new_msg_id` 是去重键，沿用 ecloud 那条线的名字（ecloud_input.py:288）
    ——换个名字去重查询就查不到了。
    """
    is_group = std_msg.chat_type == ChatType.GROUP

    metadata: Dict[str, Any] = {
        "new_msg_id": std_msg.message_id,
        "evolution_message_id": std_msg.message_id,
    }

    if is_group:
        metadata["original_sender_jid"] = std_msg.from_user

    if std_msg.reply_to_content:
        metadata["reference"] = {
            "user": std_msg.metadata.get("reply_to_name", "未知"),
            "text": std_msg.reply_to_content,
        }


    return {
        "input_timestamp": std_msg.timestamp,
        "handled_timestamp": None,
        "status": "pending",
        "from_user": from_user_id,
        "platform": "whatsapp",
        "chatroom_name": std_msg.chatroom_id if is_group else None,
        "to_user": to_user_id,
        "message_type": std_msg.message_type.value,
        "message": std_msg.content,
        "metadata": metadata,
    }


def outputmessage_to_send_params(
    message: Dict[str, Any],
    user: Dict[str, Any],
) -> Dict[str, Any]:
    """outputmessages 文档 → Evolution 发送参数。

    Raises:
        ValueError: 用户没有 whatsapp 号。必须抛——静默跳过会让这条消息
            永远 pending 躺在库里，而抛出来外层会把它落成 failed，看得见。
    """
    chatroom = message.get("chatroom_name")
    if chatroom:
        number = chatroom
    else:
        whatsapp = (user.get("platforms") or {}).get("whatsapp") or {}
        raw = whatsapp.get("id") or whatsapp.get("account")
        if not raw:
            raise ValueError(f"user {user.get('_id')} missing platforms.whatsapp.id")
        number = jid_to_number(raw)

    message_type = message.get("message_type", "text")
    text = message.get("message", "")
    metadata = message.get("metadata") or {}

    if message_type == "image":
        return {
            "number": number,
            "message_type": "image",
            "media_url": metadata.get("url"),
            "caption": text,
        }

    if message_type == "voice":
        audio_url = metadata.get("url")
        if audio_url:
            return {
                "number": number,
                "message_type": "voice",
                "media_url": audio_url,
                "text": text,
            }
        logger.warning("WhatsApp 语音缺少 metadata.url，降级为文本")

    return {
        "number": number,
        "message_type": "text",
        "text": text,
    }
