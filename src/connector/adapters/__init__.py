# -*- coding: utf-8 -*-
"""
Platform Adapters

具体平台适配器实现，支持多平台接入。
"""

from connector.adapters.discord.discord_adapter import DiscordAdapter

from connector.adapters.ecloud.ecloud_adapter import EcloudAdapter

from connector.adapters.telegram.telegram_adapter import TelegramAdapter
from connector.adapters.terminal.terminal_adapter import TerminalAdapter

from connector.adapters.whatsapp.whatsapp_adapter import WhatsAppAdapter

__all__ = [
    "TelegramAdapter",
    "DiscordAdapter",
    "EcloudAdapter",
    "TerminalAdapter",
    "WhatsAppAdapter",
]
