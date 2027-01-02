# -*- coding: utf-8 -*-
"""非微信会话里，prompt 必须能叫对名字。

这是接上 WhatsApp 后最严重的一处单平台假设，而且**完全不报错**：

`agent/prompt/chat_taskprompt.py` 里每一条核心 prompt 都写死了
`{character[platforms][wechat][nickname]}` 和 `{user[platforms][wechat][nickname]}`
（TASKPROMPT_微信对话、_语义理解、_总结、_未来_* 全都是）。而
`context.py:485` 又会给任何缺 wechat 的实体补一个
`{"id": "", "nickname": "用户"}` 的空壳好让 format 不炸。

两者一叠加：WhatsApp 用户在**每一条 prompt 里**都叫"用户"，她自己叫
"角色"。消息照常收发，日志一片安静，只是她根本不知道在跟谁说话。

修法是在补空壳的地方把当前平台的身份镜像过去，而不是去改 8 条线上
prompt 的 format 键（那才是真的危险）。
"""

import pytest

from agent.runner.context import fill_identity_defaults

pytestmark = pytest.mark.unit


def _user(**platforms):
    return {"_id": "u1", "name": "阿伟", "platforms": dict(platforms)}


def _character(**platforms):
    return {"_id": "c1", "name": "coke", "platforms": dict(platforms)}


class TestIdentityMirror:
    def test_whatsapp_identity_is_mirrored_into_the_wechat_slot(self):
        context = {
            "user": _user(whatsapp={"id": "861380", "nickname": "阿伟"}),
            "character": _character(whatsapp={"id": "861390", "nickname": "coke"}),
            "conversation": {"platform": "whatsapp"},
        }
        fill_identity_defaults(context)

        assert context["user"]["platforms"]["wechat"]["nickname"] == "阿伟"
        assert context["character"]["platforms"]["wechat"]["nickname"] == "coke"

    def test_real_wechat_identity_is_never_overwritten(self):
        context = {
            "user": _user(
                wechat={"id": "wxid_x", "nickname": "小明"},
                whatsapp={"id": "861380", "nickname": "阿伟"},
            ),
            "character": _character(wechat={"id": "wxid_c", "nickname": "coke"}),
            "conversation": {"platform": "wechat"},
        }
        fill_identity_defaults(context)

        assert context["user"]["platforms"]["wechat"]["nickname"] == "小明"
        assert context["user"]["platforms"]["wechat"]["id"] == "wxid_x"

    def test_a_wechat_user_on_a_whatsapp_conversation_keeps_wechat_untouched(self):
        context = {
            "user": _user(
                wechat={"id": "wxid_x", "nickname": "小明"},
                whatsapp={"id": "861380", "nickname": "阿伟"},
            ),
            "character": _character(wechat={"id": "wxid_c", "nickname": "coke"}),
            "conversation": {"platform": "whatsapp"},
        }
        fill_identity_defaults(context)

        assert context["user"]["platforms"]["wechat"]["id"] == "wxid_x"

    def test_placeholder_is_still_the_last_resort(self):
        context = {
            "user": {"_id": "u1", "platforms": {}},
            "character": {"_id": "c1", "platforms": {}},
            "conversation": {"platform": "telegram"},
        }
        fill_identity_defaults(context)

        assert context["user"]["platforms"]["wechat"]["nickname"] == "用户"
        assert context["character"]["platforms"]["wechat"]["nickname"] == "角色"

    def test_the_prompt_templates_actually_render_the_right_name(self):
        from agent.prompt.chat_taskprompt import TASKPROMPT_总结

        context = {
            "user": _user(whatsapp={"id": "861380", "nickname": "阿伟"}),
            "character": _character(whatsapp={"id": "861390", "nickname": "coke"}),
            "conversation": {"platform": "whatsapp"},
        }
        fill_identity_defaults(context)

        rendered = TASKPROMPT_总结.format(**context)
        assert "阿伟" in rendered
        assert "用户" not in rendered.replace("用户名", "")
