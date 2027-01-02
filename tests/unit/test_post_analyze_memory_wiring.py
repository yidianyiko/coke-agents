# -*- coding: utf-8 -*-
"""写入器接在 run() 上——这次事故的形状本身就是"函数在，没人调用"。

`_handle_memory_update` 单测全绿也说明不了任何事：2025-12-14 之后线上死掉的
不是写入逻辑，是**调用点**。agno 迁移把 `_posthandle` 里的 relation 那一半
重写进了 workflow，向量库那一半连调用都没剩下，而检索侧还在天天查。

所以这条钉子钉的是 run() 走完之后向量库里到底有没有东西，不是钉某个方法
能不能工作。
"""

import asyncio

import pytest


class _FakeResponse:
    def __init__(self, content):
        self.content = content


def _session_state():
    return {
        "user": {"_id": "u_z"},
        "character": {"_id": "c_coke"},
        "message_source": "user",
        "conversation": {"conversation_info": {"future": {}, "chat_history_str": ""}},
        "relation": {
            "uid": "u_z",
            "cid": "c_coke",
            "character_info": {
                "longterm_purpose": "",
                "shortterm_purpose": "",
                "attitude": "",
            },
            "user_info": {"realname": "", "hobbyname": "", "description": ""},
            "relationship": {
                "description": "",
                "status": "空闲",
            },
        },
    }


@pytest.mark.unit
class TestMemoryWriterIsWired:
    def test_run_writes_settings_to_the_vector_store(self, monkeypatch):
        """跑完一轮 PostAnalyze，设定记忆必须真的落库。"""
        import agent.workflows.post_analyze_workflow as paw

        written = []
        monkeypatch.setattr(
            paw,
            "upsert_one",
            lambda key, value, metadata: written.append((key, metadata["type"])),
        )

        async def _fake_arun(input=None, session_state=None):
            return _FakeResponse(
                {
                    "UserSettings": "备考-科目-执业医师：他在备考执业医师",
                    "CharacterAttitude": "认真负责",
                }
            )

        monkeypatch.setattr(paw.post_analyze_agent, "arun", _fake_arun)

        state = _session_state()
        asyncio.run(paw.PostAnalyzeWorkflow().run(session_state=state))

        assert written == [
            ("备考-科目-执业医师", "user")
        ], f"run() 没有把设定记忆写进向量库：{written}"

    def test_relation_updates_survive_a_failing_memory_write(self, monkeypatch):
        """embedding 接口挂了，relation 那半仍然要更新——两半不能互相拖累。"""
        import agent.workflows.post_analyze_workflow as paw

        def _boom(key, value, metadata):
            raise RuntimeError("DashScope 503")

        monkeypatch.setattr(paw, "upsert_one", _boom)

        async def _fake_arun(input=None, session_state=None):
            return _FakeResponse(
                {
                    "UserSettings": "作息-夜班：他上夜班",
                    "CharacterAttitude": "温和耐心",
                }
            )

        monkeypatch.setattr(paw.post_analyze_agent, "arun", _fake_arun)

        state = _session_state()
        asyncio.run(paw.PostAnalyzeWorkflow().run(session_state=state))

        assert state["relation"]["character_info"]["attitude"] == "温和耐心"


@pytest.mark.unit
class TestStyleDirectiveIsWired:
    def test_run_records_the_style_directive(self, monkeypatch):
        """跑完一轮，用户提的说话方式要求必须落进 relation（Z 那次它掉在了地上）。"""
        import agent.workflows.post_analyze_workflow as paw

        monkeypatch.setattr(paw, "upsert_one", lambda key, value, metadata: None)

        async def _fake_arun(input=None, session_state=None):
            return _FakeResponse(
                {"UserStyleDirective": "说话轻声舒缓，不阴阳怪气，不抬杠"}
            )

        monkeypatch.setattr(paw.post_analyze_agent, "arun", _fake_arun)

        state = _session_state()
        asyncio.run(paw.PostAnalyzeWorkflow().run(session_state=state))

        assert state["relation"]["character_info"]["style_directives"] == [
            "说话轻声舒缓，不阴阳怪气，不抬杠"
        ]

    def test_schema_declares_the_field(self):
        """字段不在 schema 里，模型永远不会输出它——这一步漏了整条路就是死的。"""
        from agent.schemas.post_analyze_schema import PostAnalyzeResponse

        assert "UserStyleDirective" in PostAnalyzeResponse.model_fields

    def test_prompt_asks_for_the_field(self):
        """prompt 里没写这一项，schema 有字段模型也只会填"无"。"""
        from agent.prompt.chat_taskprompt import get_post_analyze_prompt

        assert "UserStyleDirective" in get_post_analyze_prompt()
        assert "UserStyleDirective" in get_post_analyze_prompt(
            skip_future_response=True
        )
