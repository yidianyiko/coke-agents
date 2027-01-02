# -*- coding: utf-8 -*-
"""电池测试表（scripts/battery_items.py）与驱动的规格单测。

不碰 Mongo、不碰 LLM：只校验数据表结构、verified/manual 标志与
驱动模块可以在无环境变量时干净 import。
"""

import importlib

import pytest

battery_items = pytest.importorskip("scripts.battery_items")
GROUP_BY_MAJOR = battery_items.GROUP_BY_MAJOR
ITEMS = battery_items.ITEMS
validate_items = battery_items.validate_items

pytestmark = pytest.mark.unit

TABLE_CHECKMARK_IDS = {
    "1.1",
    "1.3",
    "2.1",
    "3.1",
    "3.6",
    "4.2",
    "5.1",
    "5.2",
    "5.5",
}
EXPLICIT_VERIFIED_IDS = {
    "1.6",
    "1.7",
    "3.2",
    "3.4",
    "4.3",
    "9.1",
    "9.2",
}
EXPECTED_VERIFIED_IDS = TABLE_CHECKMARK_IDS | EXPLICIT_VERIFIED_IDS


def _by_id() -> dict:
    return {item["id"]: item for item in ITEMS}


def test_validate_items_returns_no_errors():
    assert validate_items() == []


def test_exactly_32_items():
    assert len(ITEMS) == 32


def test_all_groups_present():
    assert {item["group"] for item in ITEMS} == set(GROUP_BY_MAJOR.values())


def test_verified_flags_match_table():
    actual = {item["id"] for item in ITEMS if item["verified"]}
    assert actual == EXPECTED_VERIFIED_IDS


def test_table_checkmark_rows_all_verified():
    items = _by_id()
    for item_id in TABLE_CHECKMARK_IDS:
        assert items[item_id]["verified"], f"{item_id} 表上打了✅却没 verified"


def test_931_and_932_are_skip_not_pass():
    items = _by_id()
    assert items["9.1"]["skip_reason"]
    assert items["9.2"]["skip_reason"]
    assert not items["9.1"]["turns"]
    assert not items["9.2"]["turns"]


def test_only_manual_item_is_9_3():
    manual_ids = [item["id"] for item in ITEMS if item["manual"]]
    assert manual_ids == ["9.3"]
    assert not _by_id()["9.3"]["verified"]


def test_verified_runnable_items_have_db_and_say_expectations():
    """verified 条目会出 PASS/FAIL，其判定必须有实际抓手：
    至少一条 db 断言 + 非空 say 期望（skip/manual 条目除外）。"""
    for item in ITEMS:
        if not item["verified"] or item["manual"] or item.get("skip_reason"):
            continue
        assert item["expect"]["db"], f"{item['id']} 缺 db 断言"
        say = item["expect"]["say"]
        assert say.get("contains_any") or say.get(
            "not_contains"
        ), f"{item['id']} 缺 say 期望"


def test_ids_unique_and_sorted_grouping_consistent():
    ids = [item["id"] for item in ITEMS]
    assert len(ids) == len(set(ids))
    parsed = [tuple(int(part) for part in item_id.split(".")) for item_id in ids]
    assert parsed == sorted(parsed)
    for item in ITEMS:
        major = item["id"].split(".", 1)[0]
        assert item["group"] == GROUP_BY_MAJOR[major]


def test_per_turn_say_aligned_with_turns():
    for item in ITEMS:
        per_turn = item.get("per_turn_say")
        if per_turn is not None:
            assert len(per_turn) == len(item["turns"]), item["id"]


def test_driver_imports_cleanly_without_env(monkeypatch):
    """驱动模块必须能在无栈环境时 import（依赖 CONF 的 import 都在函数体内，
    main() 有 __main__ 保护）。"""
    monkeypatch.delenv("COKE_MONGODB_HOST", raising=False)
    monkeypatch.delenv("COKE_MONGODB_PORT", raising=False)
    module = importlib.import_module("scripts.test_battery")
    assert callable(module.main)
    assert module.BATTERY_USER_ID == "ba77e12a77e12a77e12a77e1"
    from scripts.local_test_stack import USER_ID

    assert module.BATTERY_USER_ID != USER_ID
