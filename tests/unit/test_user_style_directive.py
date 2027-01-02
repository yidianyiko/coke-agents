# -*- coding: utf-8 -*-
"""用户对"你该怎么说话"的要求要有确定性落点，不能靠向量召回。

实证（Z，69460cdb…，2026-08-26 09:17）：用户投诉回复油腻，发来一整段人设
改写（"温柔理智…不抬杠、不反驳、不阴阳怪气…轻声舒缓"）。她当场答应
"好，以后都听女侠的"，**下一句立刻**"不过复习这事我可温柔不了"。

查下来这句承诺背后没有任何存储：PostAnalyze 把它记成了 user_info.description
里一条关于用户的观察（"主动为角色设定详细人设要求…"），而真正注进回复
prompt 的 relation.character_info.attitude 原封不动留着"语气亲切，对用户宠溺"
——也就是他投诉的那个油腻本身。

这类指令的语义是"从此永远生效"，所以落点必须是确定性的槽位 + 无条件注入，
不能进向量库靠召回（召不回来就等于没说）。
"""

import pytest

from agent.workflows.post_analyze_workflow import PostAnalyzeWorkflow


def _state(directives=None):
    char_info = {"attitude": "语气亲切，对用户宠溺。", "shortterm_purpose": ""}
    if directives is not None:
        char_info["style_directives"] = directives
    return {
        "user": {"_id": "u_z"},
        "character": {"_id": "c_coke"},
        "relation": {"uid": "u_z", "cid": "c_coke", "character_info": char_info},
    }


@pytest.mark.unit
class TestStyleDirectiveSlot:
    def test_directive_is_stored_on_the_relation(self):
        """用户提的说话方式要求，落进 character_info.style_directives。"""
        state = _state()

        PostAnalyzeWorkflow()._handle_style_directives(
            {"UserStyleDirective": "说话轻声舒缓，不阴阳怪气，不抬杠"}, state
        )

        assert state["relation"]["character_info"]["style_directives"] == [
            "说话轻声舒缓，不阴阳怪气，不抬杠"
        ]

    def test_none_means_no_change(self):
        """本轮没提要求时，不能把"无"写成一条指令。"""
        state = _state(["原有要求"])

        PostAnalyzeWorkflow()._handle_style_directives(
            {"UserStyleDirective": "无"}, state
        )

        assert state["relation"]["character_info"]["style_directives"] == ["原有要求"]

    def test_repeated_directive_is_not_duplicated(self):
        """同一条要求反复说，不该在槽里堆成一摞。"""
        state = _state(["说话轻声舒缓"])

        PostAnalyzeWorkflow()._handle_style_directives(
            {"UserStyleDirective": "说话轻声舒缓"}, state
        )

        assert state["relation"]["character_info"]["style_directives"] == [
            "说话轻声舒缓"
        ]

    def test_oldest_directive_drops_when_over_capacity(self):
        """槽有上限，保留最近的——prompt 不能被历史要求撑爆。"""
        state = _state(["一", "二", "三", "四", "五"])

        PostAnalyzeWorkflow()._handle_style_directives(
            {"UserStyleDirective": "六"}, state
        )

        kept = state["relation"]["character_info"]["style_directives"]
        assert len(kept) == 5, kept
        assert kept[-1] == "六"
        assert "一" not in kept

    def test_slot_is_created_when_relation_has_none(self):
        """线上存量 relation 文档里没有这个字段，第一次写要能自己建。"""
        state = _state()
        state["relation"]["character_info"].pop("style_directives", None)
        assert "style_directives" not in state["relation"]["character_info"]

        PostAnalyzeWorkflow()._handle_style_directives(
            {"UserStyleDirective": "少用网络梗"}, state
        )

        assert state["relation"]["character_info"]["style_directives"] == ["少用网络梗"]


@pytest.mark.unit
class TestStyleDirectiveContext:
    def test_block_carries_the_directive_text(self):
        from agent.prompt.chat_contextprompt import get_style_directives_context

        block = get_style_directives_context(
            _state(["说话轻声舒缓，不阴阳怪气"])["relation"], "女侠"
        )

        assert "说话轻声舒缓，不阴阳怪气" in block

    def test_empty_slot_renders_nothing(self):
        """没有要求时必须是空串——空标题段落也是污染，会让模型以为有要求。"""
        from agent.prompt.chat_contextprompt import get_style_directives_context

        assert get_style_directives_context(_state([])["relation"], "女侠") == ""
        assert get_style_directives_context({}, "女侠") == ""

    def test_directive_with_braces_survives(self):
        """指令原文里的花括号不能把 prompt 渲染带崩（str.format 的老雷）。"""
        from agent.prompt.chat_contextprompt import get_style_directives_context

        block = get_style_directives_context(
            _state(["不要用 {占位符} 这种写法"])["relation"], "女侠"
        )

        assert "{占位符}" in block
