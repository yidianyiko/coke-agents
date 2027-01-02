# -*- coding: utf-8 -*-
"""称呼必须跟着会话所在的平台走。

这是接上 WhatsApp 后**唯一一个用户直接看得见**的单平台假设：
`chat_workflow_streaming.py:850` 写死了 `platforms.wechat.nickname`，
而 `context.py:485` 会给任何缺 wechat 的用户补一个
`{"id": "", "nickname": "用户"}` 的空壳——两者一叠加，WhatsApp 用户
会被她一路叫成"用户"。不报错，只是每一句都叫错人。
"""

import pytest

from agent.utils.identity import platform_nickname

pytestmark = pytest.mark.unit


class TestPlatformNickname:
    def test_reads_the_nickname_of_the_conversations_platform(self):
        user = {
            "platforms": {
                "whatsapp": {"id": "861380", "nickname": "阿伟"},
                "wechat": {"id": "", "nickname": "用户"},
            }
        }
        assert platform_nickname(user, "whatsapp") == "阿伟"

    def test_wechat_conversation_still_reads_wechat(self):
        user = {
            "platforms": {
                "wechat": {"id": "wxid_x", "nickname": "小明"},
                "whatsapp": {"id": "861380", "nickname": "阿伟"},
            }
        }
        assert platform_nickname(user, "wechat") == "小明"

    def test_falls_back_to_any_other_platform_with_a_real_nickname(self):
        user = {
            "platforms": {
                "wechat": {"id": "", "nickname": "用户"},
                "whatsapp": {"id": "861380", "nickname": "阿伟"},
            }
        }
        assert platform_nickname(user, "telegram") == "阿伟"

    def test_falls_back_to_the_user_name_field(self):
        user = {"name": "阿伟", "platforms": {"wechat": {"id": "", "nickname": ""}}}
        assert platform_nickname(user, "whatsapp") == "阿伟"

    def test_default_when_nothing_is_known(self):
        assert platform_nickname({}, "whatsapp") == "用户"
        assert platform_nickname({}, "whatsapp", default="角色") == "角色"

    def test_placeholder_nickname_does_not_beat_the_real_name(self):
        user = {"name": "阿伟", "platforms": {"whatsapp": {"nickname": "用户"}}}
        assert platform_nickname(user, "whatsapp") == "阿伟"
