# -*- coding: utf-8 -*-
"""upsert_one 的去重查询漏了 uid，命中即跨用户覆盖。

背景：2025-12-14 起 PostAnalyze 的四个设定字段不再落库（agno 迁移只端走了
relation 那一半）。要把写入器接回来，先得修这颗雷——

    already = mongo.find_one(collection, {"metadata.type": ..., "key": key})

去重条件里没有 uid，而 `MongoDBBase.update_vector` 是**整体替换 metadata**。
两个用户产出同一个 key 时，B 会覆盖 A 的文档：value 换成 B 的，uid 也换成
B 的——A 的记忆不是泄漏，是静默消失。

线上那 4598 条设定记忆对应 4598 个不同的 (type, key)，去重一次都没命中过，
所以这颗雷至今没炸；但那也意味着接回写入器等于把它重新装上引信。
"""

import sys

import pytest


class _FakeMongo:
    """记录 find_one / insert_vector 的调用，不碰真库。"""

    def __init__(self):
        self.find_one_calls = []
        self.inserted = []

    def find_one(self, collection_name, query=None):
        self.find_one_calls.append((collection_name, query))
        return None

    def insert_vector(
        self, collection_name, key, value, key_embedding, value_embedding, metadata=None
    ):
        self.inserted.append({"key": key, "value": value, "metadata": metadata})
        return "fake_id"

    def update_vector(self, **kwargs):  # pragma: no cover - 本用例不该走到
        raise AssertionError("本用例不应命中已存在文档")


def _patched_upsert(monkeypatch):
    import util.embedding_util as eu

    fake = _FakeMongo()
    monkeypatch.setattr(eu, "MongoDBBase", lambda *a, **k: fake)
    monkeypatch.setattr(eu, "embedding_by_aliyun", lambda text, **k: [0.0, 0.1])
    return eu, fake


@pytest.mark.unit
class TestUpsertUidScope:
    def test_dedupe_query_is_scoped_by_uid(self, monkeypatch):
        """带 uid 的记忆，去重查询必须也带 uid，否则命中的是别人的文档。"""
        eu, fake = _patched_upsert(monkeypatch)

        eu.upsert_one(
            "学习状态-晚间背书",
            "用户晚上背书",
            {"type": "user", "cid": "c1", "uid": "u1"},
        )

        assert fake.find_one_calls, "应该查过一次去重"
        _, query = fake.find_one_calls[0]
        assert (
            query.get("metadata.uid") == "u1"
        ), f"去重查询没有按 uid 收窄，会撞到别的用户：{query}"

    def test_global_type_without_uid_still_dedupes(self, monkeypatch):
        """无 uid 的类型（角色种子）保持原样，不能因为修复而查不到自己。"""
        eu, fake = _patched_upsert(monkeypatch)

        eu.upsert_one(
            "角色设定-口头禅",
            "她常说'行叭'",
            {"type": "character_global", "cid": "c1"},
        )

        _, query = fake.find_one_calls[0]
        assert "metadata.uid" not in query, f"无 uid 的类型不该凭空加 uid 条件：{query}"
