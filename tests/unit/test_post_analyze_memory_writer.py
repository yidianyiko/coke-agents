# -*- coding: utf-8 -*-
"""PostAnalyze 的设定记忆写回向量库——agno 迁移时被漏掉的那一半。

事故：旧的 `post_analyze_agent._posthandle` 一个函数里做两件事：
4 次 `upsert_vector` 写向量库 + 写 relation 字段。20d5a6f（2025-12-06）删掉
legacy agent 时，新 workflow 只重写了 relation 那一半。线上表现是设定类记忆
在 2025-12-14 00:43:57 之后再无一条（同期入站流量从 231 涨到 1252 条/天，
路每天走几百次，只是尽头的写入器不在了），而检索侧一直还在查。

接回来时必须改掉旧实现的三处：
1. `CharacterPublicSettings → character_global`（无 uid、全用户共享）正是
   2026-06-16 跨用户泄漏的成因，394 条里 0 条是合法的全局设定。不能再写。
2. 知识类的类型名旧代码写的是 `chatacter_knowledge`（拼错），而检索侧查的是
   `character_knowledge`——那 573 条从来没被读到过。以检索侧为准。
3. 每条都要带 uid（见 [test_memory_upsert_uid_scope]）。
"""

import pytest

from agent.workflows.post_analyze_workflow import PostAnalyzeWorkflow


def _session_state():
    return {
        "user": {"_id": "69460cdbf09e7d5a55ad9f94"},
        "character": {"_id": "692c147e972f64f2b65da6ee"},
        "relation": {
            "uid": "69460cdbf09e7d5a55ad9f94",
            "cid": "692c147e972f64f2b65da6ee",
            "character_info": {"attitude": "", "shortterm_purpose": ""},
            "user_info": {},
            "relationship": {},
        },
    }


def _capture_upserts(monkeypatch):
    import agent.workflows.post_analyze_workflow as paw

    calls = []

    def _fake_upsert(key, value, metadata):
        calls.append({"key": key, "value": value, "metadata": metadata})
        return "fake_id"

    monkeypatch.setattr(paw, "upsert_one", _fake_upsert, raising=False)
    return calls


@pytest.mark.unit
class TestPostAnalyzeMemoryWriter:
    def test_private_setting_is_written_with_uid(self, monkeypatch):
        """私有设定落 character_private，并带上 uid 和 cid。"""
        calls = _capture_upserts(monkeypatch)
        wf = PostAnalyzeWorkflow()

        wf._handle_memory_update(
            {
                "CharacterPrivateSettings": "聊天记录-复习监督-三层机制：她在盯他背胃食管反流的用药机制"
            },
            _session_state(),
        )

        private = [c for c in calls if c["metadata"]["type"] == "character_private"]
        assert len(private) == 1, f"应该写一条私有设定，实际 {calls}"
        assert private[0]["metadata"]["uid"] == "69460cdbf09e7d5a55ad9f94"
        assert private[0]["metadata"]["cid"] == "692c147e972f64f2b65da6ee"
        assert private[0]["key"] == "聊天记录-复习监督-三层机制"

    def test_user_setting_is_written(self, monkeypatch):
        """用户设定落 user 类型。"""
        calls = _capture_upserts(monkeypatch)

        PostAnalyzeWorkflow()._handle_memory_update(
            {"UserSettings": "备考-科目-执业医师：他在备考执业医师，消化系统章节"},
            _session_state(),
        )

        assert [c["metadata"]["type"] for c in calls] == ["user"]

    def test_knowledge_uses_the_spelling_retrieval_queries(self, monkeypatch):
        """知识类写 character_knowledge——旧代码拼成 chatacter_knowledge，写了 573 条没人读得到。"""
        calls = _capture_upserts(monkeypatch)

        PostAnalyzeWorkflow()._handle_memory_update(
            {"CharacterKnowledges": "医学知识-消化-反流机制：胃酸和胃蛋白酶损伤黏膜"},
            _session_state(),
        )

        assert [c["metadata"]["type"] for c in calls] == ["character_knowledge"]

    def test_public_setting_never_lands_in_the_shared_global_bucket(self, monkeypatch):
        """CharacterPublicSettings 不得写进 character_global（2026-06-16 泄漏成因）。"""
        calls = _capture_upserts(monkeypatch)

        PostAnalyzeWorkflow()._handle_memory_update(
            {"CharacterPublicSettings": "沟通风格-语气-温柔：用户要求她轻声细语"},
            _session_state(),
        )

        types = [c["metadata"]["type"] for c in calls]
        assert "character_global" not in types, f"又写回共享桶了：{calls}"
        assert types == [
            "character_private"
        ], f"应降级为按用户隔离的私有设定，实际 {types}"
        assert calls[0]["metadata"]["uid"] == "69460cdbf09e7d5a55ad9f94"

    def test_multiple_items_are_split(self, monkeypatch):
        """一个字段里的多条信息要拆开写（旧格式用 <换行>，schema 里写的是换行）。"""
        calls = _capture_upserts(monkeypatch)

        PostAnalyzeWorkflow()._handle_memory_update(
            {"UserSettings": "作息-夜班：他上夜班<换行>备考-进度：消化系统看完了"},
            _session_state(),
        )

        assert len(calls) == 2, f"两条应该拆成两次写入，实际 {calls}"
        assert {c["key"] for c in calls} == {"作息-夜班", "备考-进度"}

    def test_nothing_written_when_model_says_none(self, monkeypatch):
        """模型输出"无"时不落库，避免把占位符写成记忆。"""
        calls = _capture_upserts(monkeypatch)

        PostAnalyzeWorkflow()._handle_memory_update(
            {
                "CharacterPublicSettings": "无",
                "CharacterPrivateSettings": "无",
                "UserSettings": "无",
                "CharacterKnowledges": "无",
            },
            _session_state(),
        )

        assert calls == []

    def test_one_failed_write_does_not_kill_the_rest(self, monkeypatch):
        """embedding 接口挂掉时，剩下的条目照写，不把 Phase 3 整个带崩。"""
        import agent.workflows.post_analyze_workflow as paw

        seen = []

        def _flaky(key, value, metadata):
            seen.append(key)
            if key == "会炸的一条":
                raise RuntimeError("DashScope 503")
            return "ok"

        monkeypatch.setattr(paw, "upsert_one", _flaky, raising=False)

        PostAnalyzeWorkflow()._handle_memory_update(
            {"UserSettings": "会炸的一条：xxx<换行>后面这条：yyy"},
            _session_state(),
        )

        assert seen == ["会炸的一条", "后面这条"], f"炸了一条就不写后面的了：{seen}"

    def test_missing_uid_skips_per_user_memory(self, monkeypatch):
        """没有 uid 时宁可不写——无 uid 的按用户记忆就是下一次跨用户泄漏。"""
        calls = _capture_upserts(monkeypatch)
        state = _session_state()
        state["user"] = {}

        PostAnalyzeWorkflow()._handle_memory_update(
            {"UserSettings": "作息-夜班：他上夜班"}, state
        )

        assert calls == []
