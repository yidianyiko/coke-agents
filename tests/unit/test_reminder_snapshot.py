# -*- coding: utf-8 -*-
"""快照层钉（Duoduo notes/delete-by-id-design.md §三/§七/§八 +
324f7fb0 唯一命中 + 4b969c46 稳定排序）。

快照是新形状的地基：id 用身份不用位置；校验打在"存下来的那份"上；
清单摆法=给事实不给禁令、全列、空清单也出块。
"""

import pytest

from agent.services.reminder_snapshot import (
    build_snapshot,
    resolve_snapshot_id,
)


def _doc(rid, title, ts=1786964400, rrule=None):
    return {
        "reminder_id": rid,
        "title": title,
        "next_trigger_time": ts,
        "rrule": rrule,
        "status": "active",
    }


@pytest.mark.unit
class TestSnapshotBlock:
    def test_block_shape_and_purpose_header(self):
        """§七/§八：一行一条 [id] 标题 时间；标题写清用途（指认），
        查询以工具为准的事实句在场——给事实不给禁令（不出现"不许"）。"""
        snapshot = build_snapshot(
            [_doc("a3f81c02deadbeef", "买水果")], "tk1", "Asia/Shanghai"
        )
        block = snapshot["block"]
        assert "[a3f81c02]" in block and "买水果" in block
        assert "用于指认要操作哪一条" in block
        assert "查询工具的结果为准" in block
        assert "不许" not in block and "禁止" not in block

    def test_empty_list_still_emits_block(self):
        """§七规矩4：空清单也出块——缺席等于沉默，沉默必然收获废话。"""
        snapshot = build_snapshot([], "tk1", "Asia/Shanghai")
        assert "现在没有挂着的提醒" in snapshot["block"]
        assert snapshot["entries"] == {}

    def test_prefix_collision_shows_full_id(self):
        """§三.1：同轮 8 位前缀冲突 → 那几条给完整 id（身份写全）。"""
        snapshot = build_snapshot(
            [
                _doc("a3f81c02deadbeef", "买水果"),
                _doc("a3f81c02feedface", "喝水", ts=1786968000),
            ],
            "tk1",
            "Asia/Shanghai",
        )
        assert "a3f81c02deadbeef" in snapshot["entries"]
        assert "a3f81c02feedface" in snapshot["entries"]
        assert "[a3f81c02]" not in snapshot["block"]

    def test_recurring_labeled(self):
        snapshot = build_snapshot(
            [_doc("7b19de44cafebabe", "上班", rrule="FREQ=DAILY")],
            "tk1",
            "Asia/Shanghai",
        )
        assert "每天" in snapshot["block"]

    def test_turn_key_bound(self):
        assert build_snapshot([], "tk-42", None)["turn_key"] == "tk-42"


@pytest.mark.unit
class TestStableOrder:
    def test_same_input_same_order(self):
        """4b969c46：中间无变化的两次快照，清单逐字相同——她答
        "第二个"读的是上一轮清单，顺序抖="第二个"换人。"""
        docs = [
            _doc("cccccccc3", "吃药", ts=1786975200),
            _doc("aaaaaaaa1", "买水果", ts=1786964400),
            _doc("bbbbbbbb2", "喝水", ts=1786968000),
        ]
        first = build_snapshot(list(docs), "tk1", "Asia/Shanghai")["block"]
        second = build_snapshot(list(reversed(docs)), "tk1", "Asia/Shanghai")["block"]
        assert first == second
        lines = [l for l in first.splitlines() if l.startswith("- [")]
        assert "买水果" in lines[0] and "喝水" in lines[1] and "吃药" in lines[2]

    def test_equal_time_tiebreak_by_id(self):
        """同时间两条 → 按 reminder_id 兜底，不许跟哈希顺序抖。"""
        docs = [_doc("bbbbbbbb2", "喝水"), _doc("aaaaaaaa1", "买水果")]
        block = build_snapshot(docs, "tk1", "Asia/Shanghai")["block"]
        lines = [l for l in block.splitlines() if l.startswith("- [")]
        assert "买水果" in lines[0] and "喝水" in lines[1]

    def test_untimed_sorts_last(self):
        docs = [
            {
                "reminder_id": "dddddddd4",
                "title": "整理房间",
                "next_trigger_time": None,
                "recurrence": {"type": "none"},
            },
            _doc("aaaaaaaa1", "买水果"),
        ]
        block = build_snapshot(docs, "tk1", "Asia/Shanghai")["block"]
        lines = [l for l in block.splitlines() if l.startswith("- [")]
        assert "买水果" in lines[0] and "整理房间" in lines[1]
        assert "待安排" in lines[1]


@pytest.mark.unit
class TestResolveSnapshotId:
    def _snapshot(self):
        return build_snapshot(
            [
                _doc("a3f81c02deadbeef", "买水果"),
                _doc("7b19de44cafebabe", "上班", ts=1786968000),
            ],
            "tk1",
            "Asia/Shanghai",
        )

    def test_exact_shown_id(self):
        assert resolve_snapshot_id(self._snapshot(), "a3f81c02") == "a3f81c02deadbeef"

    def test_full_id_and_brackets_accepted(self):
        snapshot = self._snapshot()
        assert resolve_snapshot_id(snapshot, "a3f81c02deadbeef") == "a3f81c02deadbeef"
        assert resolve_snapshot_id(snapshot, "[a3f81c02]") == "a3f81c02deadbeef"

    def test_unique_shorter_prefix_resolves(self):
        """324f7fb0：判据钉在"唯一命中"语义上——短前缀唯一命中也是
        它看过的身份。"""
        assert resolve_snapshot_id(self._snapshot(), "a3f8") == "a3f81c02deadbeef"

    def test_ambiguous_prefix_refuses(self):
        """324f7fb0 钉：两条同 4 位前缀、模型给那 4 位 → None（分不出
        不许猜），不许取第一条。"""
        snapshot = build_snapshot(
            [
                _doc("a3f81c02deadbeef", "买水果"),
                _doc("a3f8feedcafebabe", "喝水", ts=1786968000),
            ],
            "tk1",
            "Asia/Shanghai",
        )
        assert resolve_snapshot_id(snapshot, "a3f8") is None

    def test_absent_id_refuses(self):
        assert resolve_snapshot_id(self._snapshot(), "ffffffff") is None

    def test_no_snapshot_refuses(self):
        assert resolve_snapshot_id(None, "a3f81c02") is None
        assert resolve_snapshot_id({}, "a3f81c02") is None
        assert resolve_snapshot_id(self._snapshot(), "") is None
