# -*- coding: utf-8 -*-
"""架构提交 1：事实信封 schema / producer 适配 / shadow 硬门。

对应 envelope-migration-and-tests.md 的 C 组矩阵中提交 1 覆盖的部分：
schema 与违约、producer 映射（含 noop 四种 kind 的语义）、shadow 独立复查。
renderer（C1 渲染格）与组合器（C3）分别属于提交 2/3。
"""

from types import SimpleNamespace

import pytest

from agent.services import fact_envelope as fe


class TestSchemaAndViolations:
    def test_item_requires_explicit_when(self):
        with pytest.raises(ValueError):
            fe.make_item(title="吃水果")
        assert fe.make_item(title="吃水果", when=None)["when"] is None
        assert fe.make_item(title="吃水果", when=123)["when"] == 123

    def test_valid_facts_pass(self):
        facts = fe.make_facts(
            action="create",
            status="ok",
            items=[fe.make_item(id="r1", title="吃水果", when=123)],
            affected=1,
            when_kind="trigger",
        )
        assert fe.validate_facts(facts) == []

    def test_missing_when_key_is_violation(self):
        facts = fe.make_facts(
            action="create",
            status="ok",
            items=[{"id": "r1", "title": "吃水果"}],
            affected=1,
        )
        assert any("缺 when" in v for v in fe.validate_facts(facts))

    def test_failed_without_error_is_violation(self):
        facts = fe.make_facts(action="create", status="failed")
        assert any("error" in v for v in fe.validate_facts(facts))

    def test_noop_requires_kind_and_only_noop_carries_kind(self):
        no_kind = fe.make_facts(action="create", status="noop")
        assert any("noop_kind" in v for v in fe.validate_facts(no_kind))
        stray_kind = fe.make_facts(
            action="create",
            status="ok",
            noop_kind="duplicate",
            items=[fe.make_item(title="x", when=1)],
            affected=1,
        )
        assert any("noop" in v for v in fe.validate_facts(stray_kind))

    def test_counts_items_contradiction_is_violation(self):
        facts = fe.make_facts(
            action="create",
            status="ok",
            items=[fe.make_item(title="x", when=1)],
            affected=2,
        )
        assert any("矛盾" in v for v in fe.validate_facts(facts))

    def test_deliver_ok_with_empty_items_is_violation(self):
        facts = fe.make_facts(action="deliver", status="ok", items=[], affected=0)
        assert any("不允许 items 为空" in v for v in fe.validate_facts(facts))

    def test_f1_status_counts_contradictions_are_violations(self):
        empty_but_counted = fe.make_facts(
            action="delete", status="empty", items=[], affected=3
        )
        assert any(
            "empty 但 affected" in v for v in fe.validate_facts(empty_but_counted)
        )
        claimed_but_itemless = fe.make_facts(
            action="delete", status="ok", items=[], affected=5
        )
        assert any("items 为空" in v for v in fe.validate_facts(claimed_but_itemless))

    def test_f1_delete_all_scope_is_the_only_countsonly_write(self):
        delete_all = fe.make_facts(
            action="delete", status="ok", items=[], affected=5, scope="all"
        )
        assert fe.validate_facts(delete_all) == []
        update_all = fe.make_facts(
            action="update", status="ok", items=[], affected=5, scope="all"
        )
        assert any("items 为空" in v for v in fe.validate_facts(update_all))

    def test_f2_zero_or_negative_when_is_a_violation(self):
        for bad_when in (0, -5, "0"):
            facts = fe.make_facts(
                action="create",
                status="ok",
                items=[fe.make_item(id="r1", title="吃水果", when=bad_when)],
                affected=1,
            )
            assert any("when 非法" in v for v in fe.validate_facts(facts)), bad_when
        timeless = fe.make_facts(
            action="create",
            status="ok",
            items=[fe.make_item(id="r1", title="整理收件箱", when=None)],
            affected=1,
        )
        assert fe.validate_facts(timeless) == []


class TestReminderProducer:
    def test_created_maps_to_ok_with_explicit_when(self):
        facts = fe.facts_from_reminder_result(
            "create",
            {
                "ok": True,
                "status": "created",
                "reminder_id": "r1",
                "title": "吃水果",
                "next_trigger_time": 1786954800,
                "recurrence_type": "daily",
                "message": "已创建提醒「吃水果」…",
            },
        )
        assert facts["status"] == "ok"
        assert facts["items"][0] == {
            "id": "r1",
            "title": "吃水果",
            "when": 1786954800,
            "recurrence": "daily",
        }
        assert fe.validate_facts(facts) == []

    def test_timeless_todo_keeps_when_none(self):
        facts = fe.facts_from_reminder_result(
            "create",
            {
                "ok": True,
                "status": "created",
                "reminder_id": "r2",
                "title": "整理收件箱",
                "next_trigger_time": None,
                "recurrence_type": None,
            },
        )
        assert facts["items"][0]["when"] is None
        assert fe.validate_facts(facts) == []

    def test_duplicate_is_noop_duplicate_never_failed_or_empty(self):
        facts = fe.facts_from_reminder_result(
            "create",
            {
                "ok": True,
                "status": "duplicate",
                "existing_id": "r1",
                "title": "吃水果",
                "existing_next_trigger_time": 1786954800,
                "recurrence_type": "daily",
            },
        )
        assert facts["status"] == "noop"
        assert facts["noop_kind"] == "duplicate"
        assert facts["status"] not in ("failed", "empty")
        assert facts.get("scope") != "resend"
        assert fe.validate_facts(facts) == []

    def test_resend_duplicate_carries_scope(self):
        """duplicate 分型（Duoduo 88afd1e2）：service 标了 resend，信封透传
        scope="resend" 给渲染层；重放型（上一条）不带。"""
        facts = fe.facts_from_reminder_result(
            "create",
            {
                "ok": True,
                "status": "duplicate",
                "duplicate_kind": "resend",
                "existing_id": "r1",
                "title": "遛弯",
                "existing_next_trigger_time": 1786954800,
                "recurrence_type": None,
            },
        )
        assert facts["noop_kind"] == "duplicate"
        assert facts["scope"] == "resend"
        assert fe.validate_facts(facts) == []

    def test_old_shape_without_time_key_yields_violation_not_guess(self):
        facts = fe.facts_from_reminder_result(
            "create",
            {"ok": True, "status": "created", "reminder_id": "r1", "title": "x"},
        )
        assert any("缺 when" in v for v in fe.validate_facts(facts))

    def test_delete_ok_vs_already_absent_are_distinct(self):
        deleted = fe.facts_from_reminder_result(
            "delete",
            {
                "ok": True,
                "status": "deleted",
                "keyword": "散步",
                "deleted_count": 1,
                "deleted_reminders": [
                    {"reminder_id": "r9", "title": "散步", "next_trigger_time": 5}
                ],
            },
        )
        absent = fe.facts_from_reminder_result(
            "delete",
            {
                "ok": True,
                "status": "already_absent",
                "keyword": "散步",
                "deleted_count": 0,
            },
        )
        assert deleted["status"] == "ok" and deleted["counts"]["affected"] == 1
        assert absent["status"] == "noop"
        assert absent["noop_kind"] == "already_absent"

    def test_plan_noops_map_to_their_kinds(self):
        processed = fe.facts_from_reminder_result(
            "create", {"ok": True, "status": "already_processed", "no_op": True}
        )
        mismatch = fe.facts_from_reminder_result(
            "create", {"ok": False, "status": "confirmation_mismatch"}
        )
        assert processed["noop_kind"] == "already_processed"
        assert mismatch["noop_kind"] == "confirmation_mismatch"

    def test_failure_carries_error(self):
        facts = fe.facts_from_reminder_result(
            "create", {"ok": False, "error": "时间无效"}
        )
        assert facts["status"] == "failed"
        assert facts["error"] == "时间无效"
        assert fe.validate_facts(facts) == []

    def test_action_is_never_guessed(self):
        """Duoduo gate P1：不认识的 action 不得兜成 create。
        filter/list 显式映射为 query；batch/未知返回 None。"""
        filter_failed = fe.facts_from_reminder_result(
            "filter", {"ok": False, "error": "查询失败"}
        )
        assert filter_failed["action"] == "query"
        assert filter_failed["status"] == "failed"
        list_failed = fe.facts_from_reminder_result(
            "list", {"ok": False, "error": "查询失败"}
        )
        assert list_failed["action"] == "query"
        assert (
            fe.facts_from_reminder_result("batch", {"ok": False, "error": "x"}) is None
        )
        assert (
            fe.facts_from_reminder_result(
                "batch", {"ok": True, "status": "already_processed"}
            )
            is None
        )
        assert (
            fe.facts_from_reminder_result("unknown", {"ok": False, "error": "x"})
            is None
        )
        for facts in (filter_failed, list_failed):
            assert facts["action"] != "create"

    def test_unknown_shape_returns_none(self):
        assert fe.facts_from_reminder_result("filter", {"ok": True}) is None


class TestDeliveryProducer:
    def test_items_align_id_title_when_per_doc(self):
        facts = fe.facts_from_delivery_reminders(
            [
                {"reminder_id": "r1", "title": "喝水", "next_trigger_time": 100},
                {"reminder_id": "r2", "title": "吃药", "next_trigger_time": 160},
            ]
        )
        assert [item["title"] for item in facts["items"]] == ["喝水", "吃药"]
        assert [item["when"] for item in facts["items"]] == [100, 160]
        assert facts["counts"]["affected"] == 2
        assert fe.validate_facts(facts) == []

    def test_combined_display_string_never_becomes_an_item(self):
        facts = fe.facts_from_delivery_reminders(
            [
                {"reminder_id": "r1", "title": "喝水", "next_trigger_time": 100},
                {"reminder_id": "r2", "title": "吃药", "next_trigger_time": 100},
            ]
        )
        titles = [item["title"] for item in facts["items"]]
        assert "喝水；吃药" not in titles

    def test_empty_docs_return_none(self):
        assert fe.facts_from_delivery_reminders([]) is None


class TestShadowGate:
    def _dao(self, docs):
        store = {doc["reminder_id"]: doc for doc in docs}
        return SimpleNamespace(get_reminder_by_id=lambda rid: store.get(rid))

    def test_create_match(self):
        facts = fe.make_facts(
            action="create",
            status="ok",
            items=[fe.make_item(id="r1", title="吃水果", when=123)],
            affected=1,
        )
        dao = self._dao(
            [
                {
                    "reminder_id": "r1",
                    "title": "吃水果",
                    "next_trigger_time": 123,
                    "status": "active",
                }
            ]
        )
        assert fe.shadow_check_reminders(facts, dao)["match"] is True

    def test_create_mismatch_on_time(self):
        facts = fe.make_facts(
            action="create",
            status="ok",
            items=[fe.make_item(id="r1", title="吃水果", when=123)],
            affected=1,
        )
        dao = self._dao(
            [
                {
                    "reminder_id": "r1",
                    "title": "吃水果",
                    "next_trigger_time": 999,
                    "status": "active",
                }
            ]
        )
        report = fe.shadow_check_reminders(facts, dao)
        assert report["match"] is False
        assert any("when 不符" in m for m in report["mismatches"])

    def test_delete_claim_against_still_active_row(self):
        facts = fe.make_facts(
            action="delete",
            status="ok",
            items=[fe.make_item(id="r1", title="散步", when=5)],
            affected=1,
        )
        dao = self._dao([{"reminder_id": "r1", "title": "散步", "status": "active"}])
        report = fe.shadow_check_reminders(facts, dao)
        assert report["match"] is False

    def test_dao_error_reports_mismatch_not_crash(self):
        facts = fe.make_facts(
            action="create",
            status="ok",
            items=[fe.make_item(id="r1", title="x", when=1)],
            affected=1,
        )

        def boom(rid):
            raise RuntimeError("mongo hiccup")

        report = fe.shadow_check_reminders(
            facts, SimpleNamespace(get_reminder_by_id=boom)
        )
        assert report["match"] is False

    def test_shadow_is_on_by_default(self, monkeypatch):
        """默认开——默认关的代码等于没测过的代码。"""
        monkeypatch.delenv("COKE_FACT_SHADOW", raising=False)
        assert fe.shadow_enabled() is True

    def test_shadow_can_be_switched_off(self, monkeypatch):
        monkeypatch.setenv("COKE_FACT_SHADOW", "0")
        assert fe.shadow_enabled() is False


    def test_delivery_metadata_carries_facts(self):
        from agent.runner.agent_background_handler import _with_delivery_facts

        metadata = _with_delivery_facts(
            {"reminder_id": "r1", "title": "喝水"},
            [{"reminder_id": "r1", "title": "喝水", "next_trigger_time": 100}],
        )
        assert metadata["title"] == "喝水"
        assert metadata["facts"]["action"] == "deliver"
        assert metadata["facts"]["items"][0]["when"] == 100


class TestCommit3Producers:
    def test_filter_success_maps_to_query_envelope(self):
        facts = fe.facts_from_reminder_result(
            "filter",
            {
                "ok": True,
                "status": "success",
                "count": 2,
                "message": "…",
                "reminders": [
                    {
                        "reminder_id": "r1",
                        "title": "喝水",
                        "next_trigger_time": 1786608000,
                    },
                    {
                        "reminder_id": "r2",
                        "title": "整理收件箱",
                        "next_trigger_time": None,
                    },
                ],
            },
        )
        assert facts["action"] == "query" and facts["status"] == "ok"
        assert [i["title"] for i in facts["items"]] == ["喝水", "整理收件箱"]
        assert facts["items"][1]["when"] is None
        assert fe.validate_facts(facts) == []

    def test_filter_empty_is_empty(self):
        facts = fe.facts_from_reminder_result(
            "list", {"ok": True, "status": "success", "count": 0, "reminders": []}
        )
        assert facts["status"] == "empty"
        assert fe.validate_facts(facts) == []


class TestBatchProducer:
    def test_batch_maps_per_sub_operation(self):
        result = {
            "ok": True,
            "status": "success",
            "failed": 0,
            "results": [
                {
                    "ok": True,
                    "action": "create",
                    "status": "created",
                    "reminder_id": "r1",
                    "title": "喝水",
                    "next_trigger_time": 1786608000,
                    "recurrence_type": None,
                    "target": "喝水",
                    "message": "…",
                },
                {
                    "ok": True,
                    "action": "delete",
                    "status": "deleted",
                    "keyword": "散步",
                    "deleted_count": 1,
                    "target": "散步",
                    "deleted_reminders": [
                        {
                            "reminder_id": "r2",
                            "title": "散步",
                            "next_trigger_time": 1786608000,
                        }
                    ],
                },
            ],
        }
        facts_list = fe.facts_list_from_batch_result(result)
        assert [f["action"] for f in facts_list] == ["create", "delete"]
        assert all(fe.validate_facts(f) == [] for f in facts_list)

    def test_batch_with_unmappable_sub_op_fails_closed(self):
        result = {
            "ok": True,
            "results": [
                {"ok": True, "action": "mystery", "status": "??", "target": "x"}
            ],
        }
        assert fe.facts_list_from_batch_result(result) is None

    def test_batch_delete_all_sub_op_gets_scope(self):
        result = {
            "ok": True,
            "results": [
                {
                    "ok": True,
                    "action": "delete",
                    "status": "deleted",
                    "keyword": "*",
                    "deleted_count": 3,
                    "target": "*",
                }
            ],
        }
        facts_list = fe.facts_list_from_batch_result(result)
        assert facts_list[0]["scope"] == "all"
        assert fe.validate_facts(facts_list[0]) == []


class TestWhenKindDeclaration:
    def test_undeclared_when_kind_with_real_when_is_violation(self):
        facts = fe.make_facts(
            action="query",
            status="ok",
            items=[fe.make_item(id="r1", title="喝水", when=1786608000)],
            affected=1,
            total=1,
        )
        assert any("when_kind" in v for v in fe.validate_facts(facts))

    def test_declared_or_all_none_when_passes(self):
        declared = fe.make_facts(
            action="query",
            status="ok",
            items=[fe.make_item(id="r1", title="喝水", when=1786608000)],
            affected=1,
            total=1,
            when_kind="trigger",
        )
        assert fe.validate_facts(declared) == []


class TestCreateReturnsCanonicalId:
    def test_create_result_id_is_lookupable(self):
        from agent.tools.reminder.rrule_service import RRuleReminderService

        store = {}

        class FakeDAO:
            def create_reminder(self, doc):
                store[doc["reminder_id"]] = dict(doc)
                return "mongo-object-id-123"

            def get_reminder_by_id(self, rid):
                return store.get(rid)

            def close(self):
                pass

        service = RRuleReminderService(
            user_id="u1",
            character_id="c1",
            conversation_id="cv1",
            session_state={"user": {"timezone": "Asia/Shanghai"}},
            dao=FakeDAO(),
        )
        result = service.create(title="喝水", time_kind="inbox")
        assert result["ok"] and result["status"] == "created"
        assert result["reminder_id"] != "mongo-object-id-123"
        assert store.get(result["reminder_id"]) is not None
