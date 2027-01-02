# -*- coding: utf-8 -*-
"""
Channel Adapter 基础类型定义

定义统一的消息类型、会话类型、投递模式和相关数据结构。
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class MessageType(Enum):
    """消息类型"""

    TEXT = "text"
    IMAGE = "image"
    VOICE = "voice"
    VIDEO = "video"
    FILE = "file"
    REFERENCE = "reference"
    STICKER = "sticker"
    LOCATION = "location"
    CONTACT = "contact"


class ChatType(Enum):
    """会话类型"""

    PRIVATE = "private"
    GROUP = "group"
    CHANNEL = "channel"


class DeliveryMode(Enum):
    """消息投递模式"""

    POLLING = "polling"
    GATEWAY = "gateway"
    WEBHOOK = "webhook"
    HYBRID = "hybrid"


@dataclass
class ChannelCapabilities:
    """渠道能力声明"""

    message_types: List[MessageType] = field(default_factory=lambda: [MessageType.TEXT])
    chat_types: List[ChatType] = field(default_factory=lambda: [ChatType.PRIVATE])
    supports_mention: bool = False
    supports_reply: bool = False
    supports_reaction: bool = False
    supports_edit: bool = False
    supports_delete: bool = False
    supports_thread: bool = False
    supports_media_upload: bool = False
    max_text_length: int = 4096
    max_media_size_mb: int = 10


@dataclass
class StandardMessage:
    """标准消息格式"""

    message_id: Optional[str] = None
    platform: str = ""
    chat_type: ChatType = ChatType.PRIVATE

    from_user: str = ""
    from_user_db_id: Optional[str] = None
    to_user: str = ""
    to_user_db_id: Optional[str] = None
    chatroom_id: Optional[str] = None

    message_type: MessageType = MessageType.TEXT
    content: str = ""
    media_url: Optional[str] = None
    media_data: Optional[bytes] = None

    reply_to_id: Optional[str] = None
    reply_to_content: Optional[str] = None

    metadata: Dict[str, Any] = field(default_factory=dict)
    timestamp: int = 0

    status: str = "pending"


@dataclass
class UserInfo:
    """用户信息"""

    platform_user_id: str
    db_user_id: Optional[str] = None
    display_name: Optional[str] = None
    username: Optional[str] = None
    avatar_url: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
