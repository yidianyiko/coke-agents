# -*- coding: utf-8 -*-
"""spec 增项 ambiguous_target（Duoduo 批准 8e2cbf63）。

守卫拦下"哪一条？"类请求（keyword_not_in_user_text / ambiguous_title_
matches）时：不再把内部报错串发给用户（2026-08-10 事故），改为把守卫
已查到的候选**反问**出去。只承接这两种 reason——missing_user_text /
delete_all_not_explicit 不收编，行为与之前逐字一致。error 原文进
debug_summary（对用户是黑话，对我们是线索）。
"""

import pytest

from agent.services.fact_envelope import (
    facts_from_reminder_result,
    validate_facts,
)

INTERNAL = "用户本轮消息未明确包含要操作的提醒关键字或标题"


def _blocked(reason, candidates):
    return {
        "ok": False,
        "error": INTERNAL,
        "message": "提醒删除未执行…",
        "needs_confirmation": True,
        "reason": reason,
        "candidates": candidates,
    }


_SHANGBAN = {
    "title": "上班",
    "time": "08月11日10:00",
    "next_trigger_time": 1786500000,
    "reminder_id": "r1",
}


@pytest.mark.unit
class TestAmbiguousTarget:
    def test_incident_single_candidate_asks(self):
        """验收点1（事故原样）：单候选 → 反问句，内部串一个字不出现。"""
        facts = facts_from_reminder_result(
            "delete", _blocked("keyword_not_in_user_text", [_SHANGBAN])
        )
        assert validate_facts(facts) == []


    @pytest.mark.parametrize("reason", ["missing_user_text", "delete_all_not_explicit"])
    def test_other_reasons_not_annexed(self, reason):
        """验收点3：另外两种 reason 不收编——仍映射为 failed（与之前一致）。"""
        facts = facts_from_reminder_result("delete", _blocked(reason, []))
        assert facts["status"] == "failed"
        assert facts["noop_kind"] is None

    def test_error_retained_in_debug_summary(self):
        """验收点4：内部串留在 debug_summary（线索不丢）。"""
        facts = facts_from_reminder_result(
            "delete", _blocked("keyword_not_in_user_text", [_SHANGBAN])
        )
        assert INTERNAL in facts["debug_summary"]


@pytest.mark.unit
class TestKeywordMissAlsoAsks:
    """8fd5d254 ①：守卫**放行**路上的关键词落空（keyword 在原话里但对不上
    任何标题）也要反问候选——不是只有守卫拦截路才有。有候选摆出来，模型
    也就没有"编原因"的真空（②的病根）。"""

    def _miss(self, keyword, candidates):
        return {
            "ok": True,
            "status": "already_absent",
            "keyword": keyword,
            "deleted_count": 0,
            "candidates": candidates,
            "message": f"包含「{keyword}」的提醒已经不存在",
        }

    def test_miss_with_candidates_asks(self):
        facts = facts_from_reminder_result(
            "delete", self._miss("每天上午十点", [_SHANGBAN])
        )
        assert validate_facts(facts) == []
