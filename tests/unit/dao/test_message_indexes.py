# -*- coding: utf-8 -*-
"""消息集合的索引。

`inputmessages` / `outputmessages` 上**只有 `_id_`**（2026-08-25 在新加坡
那台上查的）。而这四个查询是整个服务里最热的，每一发都是全集合扫描：

| 查询 | 在哪 | 频率 |
|---|---|---|
| `{to_user, status, platform, input_timestamp}` | `read_top_inputmessages` | 每个 worker 每轮 |
| `{platform, from_user, to_user, status}` | `read_all_inputmessages`（打断检测）| 生成期间每 2s |
| `{metadata.new_msg_id}` | 入口去重 | 每条入站消息 |
| `{platform, status, expect_output_timestamp}` | 出口 worker 认领 | 每秒 |

集合小的时候看不出来；一旦上量，出口 worker 那发每秒扫全表会先把
事件循环拖垮（它和 webhook 服务器共用一个 loop）。

索引键的顺序不是随手排的：等值字段在前、范围字段在后，否则范围之后的
等值字段用不上索引。
"""

import pytest

from dao.message_dao import (
    INPUTMESSAGE_INDEXES,
    OUTPUTMESSAGE_INDEXES,
    ensure_indexes,
)

pytestmark = pytest.mark.unit


class FakeMongo:
    def __init__(self, fail_on=None):
        self.created = []
        self.fail_on = fail_on
        self.closed = False

    def create_index(self, collection, keys, **kwargs):
        if self.fail_on and collection == self.fail_on:
            raise RuntimeError("index build refused")
        self.created.append((collection, tuple(keys), kwargs))
        return "_".join(f"{k}_{v}" for k, v in keys)

    def close(self):
        self.closed = True


def _keys(created, collection):
    return [k for c, k, _ in created if c == collection]


class TestIndexSpecs:
    def test_top_inputmessages_query_is_covered(self):
        assert (
            ("to_user", 1),
            ("status", 1),
            ("platform", 1),
            ("input_timestamp", -1),
        ) in {tuple(k) for k, _ in INPUTMESSAGE_INDEXES}

    def test_interruption_detection_query_is_covered(self):
        assert (
            ("platform", 1),
            ("from_user", 1),
            ("to_user", 1),
            ("status", 1),
        ) in {tuple(k) for k, _ in INPUTMESSAGE_INDEXES}

    def test_dedup_key_is_covered_and_sparse(self):
        spec = [
            (k, o) for k, o in INPUTMESSAGE_INDEXES if k == [("metadata.new_msg_id", 1)]
        ]
        assert spec, "去重查询没有索引"
        assert spec[0][1].get("sparse") is True

    def test_output_claim_query_is_covered(self):
        assert (
            ("platform", 1),
            ("status", 1),
            ("expect_output_timestamp", 1),
        ) in {tuple(k) for k, _ in OUTPUTMESSAGE_INDEXES}

    def test_range_field_never_precedes_an_equality_field(self):
        """结构钉：范围字段排在等值字段前面时，后面的等值字段用不上索引。"""
        ranged = {"input_timestamp", "expect_output_timestamp"}
        for keys, _ in INPUTMESSAGE_INDEXES + OUTPUTMESSAGE_INDEXES:
            names = [k for k, _ in keys]
            hit = [i for i, n in enumerate(names) if n in ranged]
            if hit:
                assert hit[0] == len(names) - 1, f"范围字段不在末位: {names}"


class TestEnsureIndexes:
    def test_creates_every_declared_index(self):
        mongo = FakeMongo()
        assert ensure_indexes(mongo=mongo) is True

        assert len(_keys(mongo.created, "inputmessages")) == len(INPUTMESSAGE_INDEXES)
        assert len(_keys(mongo.created, "outputmessages")) == len(OUTPUTMESSAGE_INDEXES)

    def test_builds_in_background_so_prod_keeps_serving(self):
        mongo = FakeMongo()
        ensure_indexes(mongo=mongo)
        for _c, _k, opts in mongo.created:
            assert opts.get("background") is True

    def test_failure_is_logged_not_raised(self):
        mongo = FakeMongo(fail_on="outputmessages")
        assert ensure_indexes(mongo=mongo) is False

    def test_partial_failure_still_builds_the_rest(self):
        mongo = FakeMongo(fail_on="outputmessages")
        ensure_indexes(mongo=mongo)
        assert _keys(mongo.created, "inputmessages"), "一个集合失败不该拖累另一个"


class TestWiredIntoBoot:
    def test_runner_calls_it_at_startup(self):
        from pathlib import Path

        src = Path("src/agent/runner/agent_runner.py").read_text()
        assert "ensure_message_indexes" in src, "代码里声明了索引、启动时不建，等于没建"
