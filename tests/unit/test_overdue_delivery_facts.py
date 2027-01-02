# -*- coding: utf-8 -*-
"""**迟了多久是事实，怎么说是模型的判断**（2026-08-17 她机器上实撞）。

她合上电脑两天，机器醒来后**一分钟里补发六条**，每条还说「XX时间到啦」：
```
10:42 吃午饭时间到啦     ← 原定 8-16 12:00，实际迟了 22 小时
```
**这是 DueGuard 的镜像**：那边拦"没到点却说到点"，这边是"迟到还说到点"，
同为**系统声称的时间 ≠ 真实时间**。

**只放事实、不定措辞**（Duoduo 10:46 裁定，我原本写了两条"必须怎么说"
的规则被砍）：
```
迟了多少秒        有唯一答案 → 代码算，进事实
迟这么久该怎么说  没有唯一答案 → 模型看着办（写死阈值＝又造一条死规则）
```
"""

import pytest

from agent.services.fact_envelope import (
    facts_from_delivery_reminders,
    make_item,
    validate_facts,
)

_NOW = 1786934520


def _doc(title, when, recurrence="daily"):
    return {
        "reminder_id": f"id-{title}",
        "title": title,
        "next_trigger_time": when,
        "recurrence": {"type": recurrence} if recurrence else None,
    }


@pytest.mark.unit
class TestOverdueIsAFact:
    def test_late_delivery_carries_how_late(self):
        facts = facts_from_delivery_reminders(
            [_doc("吃午饭", _NOW - 22 * 3600)], now_ts=_NOW
        )
        assert facts["items"][0]["overdue_seconds"] == 22 * 3600

    def test_on_time_delivery_carries_nothing_extra(self):
        """★ 反向钉：**准点触发一个字都不许变**——没有它，我们分不出
        这次改动伤没伤到好的那条路。"""
        facts = facts_from_delivery_reminders([_doc("喝水", _NOW)], now_ts=_NOW)
        assert "overdue_seconds" not in facts["items"][0], facts["items"][0]

    def test_early_delivery_is_never_marked_overdue(self):
        facts = facts_from_delivery_reminders([_doc("喝水", _NOW + 600)], now_ts=_NOW)
        assert "overdue_seconds" not in facts["items"][0]

    def test_burst_keeps_each_items_own_lateness(self):
        """连发时**每条各自迟了多久**都要带上——合不合成一句是它的判断，
        我们只负责把这份事实给全。"""
        facts = facts_from_delivery_reminders(
            [_doc("吃午饭", _NOW - 22 * 3600), _doc("吃药", _NOW - 20 * 3600)],
            now_ts=_NOW,
        )
        assert [item["overdue_seconds"] for item in facts["items"]] == [
            22 * 3600,
            20 * 3600,
        ]

    def test_facts_stay_valid(self):
        facts = facts_from_delivery_reminders(
            [_doc("吃午饭", _NOW - 3600)], now_ts=_NOW
        )
        assert validate_facts(facts) == []

    def test_item_builder_ignores_zero_and_none(self):
        assert "overdue_seconds" not in make_item(title="x", when=_NOW)
        assert "overdue_seconds" not in make_item(
            title="x", when=_NOW, overdue_seconds=0
        )


@pytest.mark.unit
def test_no_threshold_rule_was_added():
    """★ 结构钉（我自己写过、被砍掉的那两条）：**这里不许出现阈值**。
    「超过 X 分钟就必须说错过了」是死规则；她两天前刚让我们清这种东西。
    判据=源码里不出现写死的秒数阈值常量。
    """
    import inspect

    from agent.services import fact_envelope
    from tests.support.source_text import source_without_comments

    source = source_without_comments(fact_envelope.facts_from_delivery_reminders)
    for banned in ("3600", "1800", "600", "OVERDUE_THRESHOLD"):
        assert banned not in source, banned
