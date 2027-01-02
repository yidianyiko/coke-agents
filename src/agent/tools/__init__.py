# -*- coding: utf-8 -*-
"""
Agno Tools Module

Contains tool functions that can be called by Agents.

Tools:
- context_retrieve_tool: 向量检索（角色设定、用户资料、知识库）
- reminder_tool: 提醒管理（CRUD）
- web_search_tool: 联网搜索（博查 Search API）
- voice2text_tool: 语音转文字
- text2voice_tool: 文字转语音
- image2text_tool: 图片识别
- image_send_tool: 图片发送
- image_generate_tool: 文生图
- moments_tool: 朋友圈发布
- photo_delete_tool: 照片删除
- set_user_timezone: 用户时区设置
"""

from agent.tools.album_tools import moments_tool, photo_delete_tool
from agent.tools.context_retrieve_tool import context_retrieve_tool
from agent.tools.image_tools import (
    image2text_tool,
    image_generate_tool,
    image_send_tool,
)
from agent.tools.timezone_tools import set_user_timezone
from agent.tools.voice_tools import text2voice_tool, voice2text_tool
from agent.tools.web_search_tool import web_search_tool

__all__ = [
    "context_retrieve_tool",
    "web_search_tool",
    "set_user_timezone",
    "voice2text_tool",
    "text2voice_tool",
    "image2text_tool",
    "image_send_tool",
    "image_generate_tool",
    "moments_tool",
    "photo_delete_tool",
]
