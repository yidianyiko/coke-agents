# -*- coding: utf-8 -*-
"""
Channel Adapter 统一接口层

提供多平台接入的统一接口，支持轮询和 Gateway 两种运行模式。
"""

from connector.channel.adapter import ChannelAdapter
from connector.channel.gateway_adapter import GatewayAdapter
from connector.channel.polling_adapter import PollingAdapter
from connector.channel.webhook_adapter import WebhookAdapter, WebhookConfig
from connector.channel.registry import ChannelRegistry, channel_registry
from connector.channel.types import (
    ChannelCapabilities,
    ChatType,
    DeliveryMode,
    MessageType,
    StandardMessage,
    UserInfo,
)

__all__ = [
    "MessageType",
    "ChatType",
    "DeliveryMode",
    "ChannelCapabilities",
    "StandardMessage",
    "UserInfo",
    "ChannelAdapter",
    "PollingAdapter",
    "GatewayAdapter",
    "WebhookAdapter",
    "WebhookConfig",
    "ChannelRegistry",
    "channel_registry",
]
