# -*- coding: utf-8 -*-
"""她不该对 WhatsApp 用户说"微信"。

线上每条核心 prompt 都写死了平台名：

    TASKPROMPT_微信对话:  "...through messages via 微信.现在你们正在微信上进行聊天..."
    CONTEXTPROMPT_消息来源_用户消息: "这是 {...} 通过微信发送给你的真实消息."

WhatsApp 用户会被告知自己在微信上，她也可能顺口这么说回去。

**为什么这个改动要格外小心**：三个渲染点（chat/prepare/post_analyze 的
`_render_template`）在 format 失败时都是**整段降级成未渲染模板**——少一个
键，露出来的不止这个占位符，是名字、时间、关系全部。这就是仓库里那段
"str.format prompt corruption" 的历史。

所以 `platform_name` 放进 `fill_identity_defaults`：那个函数本来就是
"把 context 补成 prompt 能安全渲染的样子"，且 `context_prepare` 是所有
渲染路径的唯一入口（agent_handler + agent_background_handler 共 5 处，
`context_prepare_charonly` 没有调用者）。
"""

import pytest

from agent.runner.context import fill_identity_defaults, platform_display_name

pytestmark = pytest.mark.unit


class TestDisplayName:
    def test_known_platforms(self):
        assert platform_display_name("wechat") == "微信"
        assert platform_display_name("whatsapp") == "WhatsApp"
        assert platform_display_name("telegram") == "Telegram"

    def test_unknown_platform_uses_its_own_id(self):
        assert platform_display_name("mastodon") == "mastodon"
        assert platform_display_name("signal") == "signal"

    def test_empty_platform_never_yields_an_empty_sentence(self):
        assert platform_display_name("") == "消息"
        assert platform_display_name(None) == "消息"


class TestContextAlwaysCarriesIt:
    def _ctx(self, platform):
        return {
            "user": {"_id": "u1", "name": "阿伟", "platforms": {}},
            "character": {"_id": "c1", "name": "coke", "platforms": {}},
            "conversation": {"platform": platform},
        }

    def test_whatsapp_conversation(self):
        ctx = self._ctx("whatsapp")
        fill_identity_defaults(ctx)
        assert ctx["platform_name"] == "WhatsApp"

    def test_wechat_conversation_unchanged(self):
        ctx = self._ctx("wechat")
        fill_identity_defaults(ctx)
        assert ctx["platform_name"] == "微信"

    def test_key_exists_even_without_a_conversation(self):
        """这条最要紧：键缺席 → format 抛 KeyError → **整段 prompt 降级**。"""
        ctx = {"user": {"_id": "u1"}, "character": {"_id": "c1"}}
        fill_identity_defaults(ctx)
        assert "platform_name" in ctx


class TestLivePromptsRender:
    """拿真模板过一遍 format，确认不再出现"微信"、也不炸。"""

    def _ctx(self, platform):
        ctx = {
            "user": {
                "_id": "u1",
                "name": "阿伟",
                "platforms": {"whatsapp": {"id": "861", "nickname": "阿伟"}},
            },
            "character": {
                "_id": "c1",
                "name": "coke",
                "platforms": {"whatsapp": {"id": "862", "nickname": "coke"}},
            },
            "conversation": {"platform": platform},
        }
        fill_identity_defaults(ctx)
        return ctx

    @pytest.mark.parametrize("name", ["TASKPROMPT_总结"])
    def test_taskprompt_says_whatsapp_not_wechat(self, name):
        import agent.prompt.chat_taskprompt as tp

        rendered = getattr(tp, name).format(**self._ctx("whatsapp"))
        assert "WhatsApp" in rendered
        assert "微信" not in rendered, f"{name} 还在对 WhatsApp 用户说微信"

    @pytest.mark.parametrize("name", ["TASKPROMPT_总结"])
    def test_wechat_conversations_still_say_wechat(self, name):
        import agent.prompt.chat_taskprompt as tp

        rendered = getattr(tp, name).format(**self._ctx("wechat"))
        assert "微信" in rendered, f"{name} 把微信那条路也改坏了"

    def test_context_source_prompt(self):
        from agent.prompt.chat_contextprompt import CONTEXTPROMPT_消息来源_用户消息

        rendered = CONTEXTPROMPT_消息来源_用户消息.format(**self._ctx("whatsapp"))
        assert "WhatsApp" in rendered
        assert "微信" not in rendered

    def test_no_placeholder_survives_rendering(self):
        """渲染后还剩 `{` 说明有键没喂上——线上会整段降级。"""
        import agent.prompt.chat_taskprompt as tp
        from agent.prompt.chat_contextprompt import CONTEXTPROMPT_消息来源_用户消息

        ctx = self._ctx("whatsapp")
        for template in (
            tp.TASKPROMPT_总结,
            CONTEXTPROMPT_消息来源_用户消息,
        ):
            rendered = template.format(**ctx)
            assert "{" not in rendered, f"还有没喂上的占位符: {rendered[:120]}"


class TestOnboardingWording:
    def test_onboarding_no_longer_says_wechat(self):
        from pathlib import Path

        src = Path("src/agent/prompt/onboarding_prompt.py").read_text()
        assert "微信消息" not in src, (
            "onboarding 里的'分多条微信消息'是在讲短消息风格，" "不该把平台名焊死在里面"
        )
