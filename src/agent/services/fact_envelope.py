# -*- coding: utf-8 -*-
"""工具和提醒触发流程提供给回复模型的结构化事实。"""

import logging
import time
import os
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

ACTIONS = (
    "create",
    "update",
    "delete",
    "query",
    "deliver",
    "search",
    "ask",
    "undo",
    "batch",
)
STATUSES = ("ok", "noop", "partial", "empty", "failed")
NOOP_KINDS = (
    "duplicate",
    "already_absent",
    "already_processed",
    "confirmation_mismatch",
    "ambiguous_target",
    "missing_new_value",
    "missing_clock",
    "missing_month_day",
    "missing_city",
    "undo_empty",
    "undo_expired",
    "delete_all_confirm",
    "target_not_in_list",
    "target_gone",
    "snapshot_unavailable",
    "tool_protocol_error",
    "target_needs_confirmation",
    "similar_exists",
    "action_target_absent",
    "unsupported_recurrence",
)

def reminder_write_failed(state: Dict[str, Any]) -> bool:
    """当前操作确实失败时，回复和后续规划都不能追加成功承诺。追问仍可对话。"""
    tool = state.get("tool_execution_context") or {}
    details = tool.get("details") or {}
    actions = {"create", "update", "delete"}
    results = details.get("batch_facts") or [details.get("facts")]
    if not any(results):
        return (
            tool.get("action_executed") in actions
            and tool.get("intent_fulfilled") is False
        )
    return any(
        facts
        and facts.get("action") in actions
        and (
            facts.get("status") == "failed"
            or facts.get("noop_kind") == "tool_protocol_error"
        )
        for facts in results
    )


_MISSING = object()


def make_item(
    *,
    id: str = "",
    title: str,
    when=_MISSING,
    recurrence: Optional[str] = None,
    month_day: int | str | None = None,
    when_from=None,
    rolled: bool = False,
    overdue_seconds: Optional[int] = None,
) -> Dict[str, Any]:
    """一条 facts item。`when` 没有默认值：producer 必须显式给出
    （int 时间戳或 None=无时间收集箱）——"不知道"不是合法值（spec §1）。
    when_from/rolled（update 成分合并专用）：合并是替她推断的，推断必须
    可见可纠正（Duoduo 2302fe10 硬规矩②③）——from→to 与顺延都要说出口。"""
    if when is _MISSING:
        raise ValueError("facts item 必须显式给出 when（int 或 None）")
    normalized_recurrence = (
        None if str(recurrence or "").strip().lower() in ("", "none") else recurrence
    )
    item = {
        "id": str(id or ""),
        "title": str(title or ""),
        "when": when,
        "recurrence": normalized_recurrence,
    }
    if normalized_recurrence == "monthly" and month_day is not None:
        item["month_day"] = month_day
    if when_from is not None:
        item["when_from"] = when_from
    if rolled:
        item["rolled"] = True
    if overdue_seconds:
        item["overdue_seconds"] = int(overdue_seconds)
    return item


def make_facts(
    *,
    action: str,
    status: str,
    items: Optional[List[Dict[str, Any]]] = None,
    affected: int = 0,
    total: Optional[int] = None,
    noop_kind: Optional[str] = None,
    error: Optional[str] = None,
    scope: Optional[str] = None,
    when_kind: Optional[str] = None,
    debug_summary: str = "",
) -> Dict[str, Any]:
    """构造 facts。构造自由 + 显式校验：这里不做任何静默修正，七种违约组合
    validate_facts 提供结构化事实的契约检查。

    scope="all" 是 delete-all 的显式标记：服务层对 keyword="*" 只返回数量、
    不返回逐条文档，所以"清空"允许 items 为空——但必须亮明身份，普通写操作
    affected>0 而 items 为空仍是违约（F1）。
    """
    return {
        "action": action,
        "status": status,
        "noop_kind": noop_kind,
        "items": list(items or []),
        "counts": {"affected": int(affected), "total": total},
        "error": error,
        "scope": scope,
        "when_kind": when_kind,
        "debug_summary": str(debug_summary or ""),
    }


def validate_facts(facts: Dict[str, Any]) -> List[str]:
    """返回违约清单；空列表 = 合规。下游对任何违约 fail-closed（spec §7）。"""
    violations: List[str] = []
    if not isinstance(facts, dict):
        return ["facts 不是 dict"]
    if facts.get("action") not in ACTIONS:
        violations.append(f"非法 action: {facts.get('action')!r}")
    if facts.get("status") not in STATUSES:
        violations.append(f"非法 status: {facts.get('status')!r}")
    if facts.get("status") == "noop" and facts.get("noop_kind") not in NOOP_KINDS:
        violations.append(f"noop 缺少合法 noop_kind: {facts.get('noop_kind')!r}")
    if facts.get("status") != "noop" and facts.get("noop_kind") is not None:
        violations.append("非 noop 状态不得携带 noop_kind")
    if facts.get("status") == "failed" and not facts.get("error"):
        violations.append("failed 必须给出 error")
    items = facts.get("items")
    if not isinstance(items, list):
        violations.append("items 不是 list")
        items = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            violations.append(f"items[{index}] 不是 dict")
            continue
        if "when" not in item:
            violations.append(f"items[{index}] 缺 when 键（producer 违约）")
        else:
            when = item.get("when")
            if when is not None and (not isinstance(when, int) or when <= 0):
                violations.append(
                    f"items[{index}] when 非法（须为正整数时间戳或 None）: {when!r}"
                )
        if not str(item.get("title") or "").strip():
            violations.append(f"items[{index}] 缺 title")
    if facts.get("when_kind") is None and any(
        isinstance(item, dict) and item.get("when") is not None for item in items
    ):
        violations.append("存在非 None 的 when 但未声明 when_kind")
    counts = facts.get("counts") or {}
    affected = counts.get("affected")
    if not isinstance(affected, int) or affected < 0:
        violations.append(f"counts.affected 非法: {affected!r}")
        affected = None
    status = facts.get("status")
    action = facts.get("action")
    if status == "empty" and isinstance(affected, int) and affected != 0:
        violations.append(f"empty 但 affected={affected}（本来就没有 ⟹ 0）")
    if status == "ok" and action in ("create", "deliver"):
        if isinstance(affected, int) and affected != len(items):
            violations.append(
                f"{action}/ok 的 affected({affected}) 与 items({len(items)}) 矛盾"
            )
        if not items:
            violations.append(f"{action}/ok 不允许 items 为空")
    if (
        status == "ok"
        and action in ("update", "delete", "query")
        and isinstance(affected, int)
        and affected > 0
        and not items
        and not (action == "delete" and facts.get("scope") == "all")
    ):
        violations.append(f"{action}/ok affected={affected} 但 items 为空")
    return violations


def _schedule_fields(doc: dict) -> dict:
    rec = doc.get("recurrence")
    if not isinstance(rec, dict):
        return {}
    return {"recurrence": rec.get("type"), "month_day": rec.get("month_day")}


def facts_from_reminder_result(
    action: str, result: Dict[str, Any]
) -> Optional[Dict[str, Any]]:
    """把 ReminderService/计划守卫 的结果映射成 facts。

    只信任结果自带的权威字段（title/next_trigger_time/recurrence_type/
    *_reminders 文档）；字段缺失原样暴露为违约，绝不猜。
    映射不认识的形状返回 None（宁缺毋滥）。
    """
    if not isinstance(result, dict):
        return None
    status = result.get("status")
    message = str(result.get("message") or "")

    if action == "batch":
        return None
    if action in ("ask_which", "undo_last"):
        mapped_action = "ask" if action == "ask_which" else "undo"
    elif action in ACTIONS:
        mapped_action = action
    elif action in ("filter", "list"):
        mapped_action = "query"
    else:
        return None

    if action == "ask_which":
        candidates = result.get("candidates") or []
        return make_facts(
            action="ask",
            status="noop",
            noop_kind="ambiguous_target",
            items=[
                make_item(
                    id=str(c.get("reminder_id") or ""),
                    title=str(c.get("title") or ""),
                    when=c.get("next_trigger_time"),
                )
                for c in candidates
                if isinstance(c, dict)
            ],
            when_kind="trigger",
            debug_summary=str(result.get("intent") or ""),
        )

    if action == "undo_last":
        if status == "undone":
            restored = result.get("restored_reminders") or []
            return make_facts(
                action="undo",
                status="ok",
                items=[
                    make_item(
                        id=str(doc.get("reminder_id") or ""),
                        title=str(doc.get("title") or ""),
                        when=doc.get("next_trigger_time"),
                        **_schedule_fields(doc),
                    )
                    for doc in restored
                    if isinstance(doc, dict)
                ],
                affected=int(result.get("restored_count", 0)),
                when_kind="trigger",
                debug_summary=message,
            )
        return make_facts(
            action="undo",
            status="noop",
            noop_kind=(
                "undo_expired" if status == "undo_expired" else "undo_empty"
            ),
            debug_summary=message,
        )
    reason = str(result.get("reason") or "")
    if reason == "delete_all_needs_confirmation":
        candidates = result.get("candidates") or []
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind="delete_all_confirm",
            scope="all",
            total=int(result.get("active_count") or len(candidates) or 0),
            debug_summary=message,
        )
    if reason == "id_not_in_snapshot":
        candidates = result.get("candidates") or []
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind="target_not_in_list",
            items=[
                make_item(
                    id=str(c.get("reminder_id") or ""),
                    title=str(c.get("title") or ""),
                    when=c.get("next_trigger_time"),
                )
                for c in candidates
                if isinstance(c, dict) and str(c.get("title") or "").strip()
            ],
            when_kind="trigger",
            debug_summary=message,
        )
    if reason == "target_gone":
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind="target_gone",
            debug_summary=message,
        )
    if reason == "snapshot_unavailable":
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind="snapshot_unavailable",
            debug_summary=message,
        )
    if reason == "action_target_absent":
        return make_facts(
            action={
                "update": "update", "delete": "delete",
            }.get(str(result.get("intended_action") or ""), "update"),
            status="noop",
            noop_kind="action_target_absent",
            items=(
                [make_item(id="", title=str(result.get("title") or ""), when=None)]
                if str(result.get("title") or "").strip()
                else []
            ),
            debug_summary=message,
        )
    if reason == "unsupported_recurrence":
        title_text = str(result.get("title") or "").strip()
        items = [make_item(id="", title=title_text, when=None)] if title_text else []
        existing = result.get("existing") or {}
        if items and existing.get("title"):
            items.append(
                make_item(
                    id=str(existing.get("reminder_id") or ""),
                    title=str(existing.get("title") or ""),
                    when=existing.get("next_trigger_time"),
                    recurrence=existing.get("recurrence"),
                    month_day=existing.get("month_day"),
                )
            )
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind="unsupported_recurrence",
            items=items,
            when_kind=("trigger" if len(items) > 1 else None),
            scope=f"unsupported:{result.get('unsupported') or ''}",
            debug_summary=message,
        )
    if reason == "similar_exists":
        existing = result.get("existing") or {}
        wanted = result.get("wanted_recurrence") or "none"
        if wanted == "monthly" and result.get("wanted_month_day") is not None:
            wanted = f"monthly:{result['wanted_month_day']}"
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind="similar_exists",
            items=[
                make_item(
                    id=str(existing.get("reminder_id") or ""),
                    title=str(existing.get("title") or ""),
                    when=existing.get("next_trigger_time"),
                    recurrence=existing.get("recurrence"),
                    month_day=existing.get("month_day"),
                )
            ],
            when_kind="trigger",
            scope=f"wanted:{wanted}",
            debug_summary=message,
        )
    if reason == "target_needs_confirmation":
        candidates = result.get("candidates") or []
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind="target_needs_confirmation",
            items=[
                make_item(
                    id=str(c.get("reminder_id") or ""),
                    title=str(c.get("title") or ""),
                    when=c.get("next_trigger_time"),
                )
                for c in candidates
                if isinstance(c, dict) and str(c.get("title") or "").strip()
            ],
            when_kind="trigger",
            debug_summary=message,
        )
    if reason in ("ambiguous_target", "ambiguous_title_matches"):
        candidates = result.get("candidates") or []
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind="ambiguous_target",
            items=[
                make_item(
                    id=str(c.get("reminder_id") or ""),
                    title=str(c.get("title") or ""),
                    when=c.get("next_trigger_time"),
                )
                for c in candidates
                if isinstance(c, dict) and str(c.get("title") or "").strip()
            ],
            when_kind="trigger",
            debug_summary=message,
        )
    if reason in (
        "keyword_retired",
        "trigger_time_retired",
        "components_invalid",
    ):
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind="tool_protocol_error",
            debug_summary=str(result.get("error") or message),
        )

    if status == "already_processed":
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind="already_processed",
            debug_summary=message,
        )
    if status == "confirmation_mismatch":
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind="confirmation_mismatch",
            debug_summary=message,
        )

    if reason == "missing_month_day":
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind=reason,
            debug_summary=message,
        )

    if (
        result.get("needs_confirmation")
        and result.get("reason") == "missing_clock"
        and mapped_action == "create"
    ):
        target_title = str(result.get("title") or "").strip()
        return make_facts(
            action="create",
            status="noop",
            noop_kind="missing_clock",
            items=(
                [make_item(id="", title=target_title, when=None)]
                if target_title
                else []
            ),
            scope=str(result.get("ask_variant") or "day"),
            debug_summary=str(result.get("error") or result.get("message") or ""),
        )

    if (
        result.get("needs_confirmation")
        and result.get("reason") == "missing_new_value"
        and mapped_action == "update"
    ):
        target_title = str(result.get("keyword") or "").strip()
        return make_facts(
            action="update",
            status="noop",
            noop_kind="missing_new_value",
            items=(
                [make_item(id="", title=target_title, when=None)]
                if target_title
                else []
            ),
            debug_summary=str(result.get("error") or result.get("message") or ""),
        )

    if (
        result.get("needs_confirmation")
        and result.get("reason")
        in ("keyword_not_in_user_text", "ambiguous_title_matches")
        and mapped_action in ("delete", "update")
    ):
        candidate_items = [
            make_item(
                id=str(c.get("reminder_id") or ""),
                title=str(c.get("title") or ""),
                when=(
                    c.get("next_trigger_time")
                    if isinstance(c.get("next_trigger_time"), int)
                    and c.get("next_trigger_time") > 0
                    else None
                ),
            )
            for c in (result.get("candidates") or [])
            if isinstance(c, dict) and str(c.get("title") or "").strip()
        ]
        return make_facts(
            action=mapped_action,
            status="noop",
            noop_kind="ambiguous_target",
            items=candidate_items,
            when_kind=(
                "trigger" if any(item.get("when") for item in candidate_items) else None
            ),
            debug_summary=str(result.get("error") or message),
        )

    if not result.get("ok"):
        failed_target = str(result.get("target") or "").strip()
        return make_facts(
            action=mapped_action,
            status="failed",
            items=(
                [make_item(title=failed_target, when=None)] if failed_target else []
            ),
            error=str(message or result.get("error") or "未知错误"),
            debug_summary=str(result.get("error") or message or ""),
            scope="raw_error" if not message and result.get("error") else None,
        )

    if mapped_action == "query" and status == "success":
        docs = result.get("reminders") or []
        items = [
            make_item(
                id=str(doc.get("reminder_id") or ""),
                title=str(doc.get("title") or ""),
                when=doc.get("next_trigger_time"),
                **_schedule_fields(doc),
            )
            for doc in docs
            if isinstance(doc, dict)
        ]
        return make_facts(
            action="query",
            status="ok" if items else "empty",
            items=items,
            affected=len(items),
            total=int(result.get("count") or len(items)),
            when_kind="trigger",
            scope=result.get("filter_scope"),
            debug_summary=message,
        )

    if action == "create" and status in ("created", "duplicate"):
        is_inbox = result.get("time_kind") == "inbox" or (
            "next_trigger_time" in result and result.get("next_trigger_time") is None
        )
        item_kwargs: Dict[str, Any] = {
            "id": str(result.get("reminder_id") or result.get("existing_id") or ""),
            "title": str(result.get("title") or ""),
            "recurrence": result.get("recurrence_type"),
            "month_day": result.get("month_day"),
        }
        if "next_trigger_time" in result:
            item_kwargs["when"] = result.get("next_trigger_time")
        elif "existing_next_trigger_time" in result:
            item_kwargs["when"] = result.get("existing_next_trigger_time")
        item = (
            make_item(**item_kwargs)
            if "when" in item_kwargs
            else {
                "id": item_kwargs["id"],
                "title": item_kwargs["title"],
                "recurrence": item_kwargs["recurrence"],
            }
        )
        if status == "duplicate":
            return make_facts(
                action="create",
                status="noop",
                noop_kind="duplicate",
                items=[item],
                affected=1,
                scope=(
                    "resend"
                    if result.get("duplicate_kind") == "resend"
                    else None
                ),
                when_kind=None if is_inbox else "trigger",
                debug_summary=message,
            )
        shifted_from = str(result.get("day_shifted_from") or "").strip()
        assumed_from = str(result.get("assumed_from") or "").strip()
        scope_val: Optional[str] = (
            "untimed"
            if is_inbox
            else (
                f"assumed:{assumed_from}"
                if assumed_from
                else (f"shift:{shifted_from}" if shifted_from else None)
            )
        )
        return make_facts(
            action="create",
            status="ok",
            items=[item],
            affected=1,
            when_kind=None if is_inbox else "trigger",
            scope=scope_val,
            debug_summary=message,
        )


    if action == "update":
        updated = list(result.get("updated_reminders") or [])
        if not updated and result.get("reminder_id") and result.get("status") == "updated":
            updated = [result]
        items = [
            make_item(
                id=str(doc.get("reminder_id") or ""),
                title=str(doc.get("title") or ""),
                when=doc.get("next_trigger_time"),
                **_schedule_fields(doc),
                when_from=doc.get("merge_from_trigger_time"),
                rolled=bool(doc.get("merge_rolled")),
            )
            for doc in updated
            if isinstance(doc, dict)
        ]
        updated_count = int(result.get("updated_count") or 0)
        if updated_count == 0 and items and result.get("status") == "updated":
            updated_count = len(items)
        return make_facts(
            action="update",
            status="ok" if updated_count > 0 else "empty",
            items=items,
            affected=updated_count,
            when_kind="trigger" if any(it.get("when") is not None for it in items) else None,
            debug_summary=message,
        )

    if action == "delete":
        if status == "already_absent":
            keyword = str(result.get("keyword") or "")
            miss_candidates = [
                make_item(
                    id=str(c.get("reminder_id") or ""),
                    title=str(c.get("title") or ""),
                    when=(
                        c.get("next_trigger_time")
                        if isinstance(c.get("next_trigger_time"), int)
                        and c.get("next_trigger_time") > 0
                        else None
                    ),
                )
                for c in (result.get("candidates") or [])
                if isinstance(c, dict) and str(c.get("title") or "").strip()
            ]
            if keyword != "*" and miss_candidates:
                return make_facts(
                    action="delete",
                    status="noop",
                    noop_kind="ambiguous_target",
                    items=miss_candidates,
                    when_kind=(
                        "trigger"
                        if any(item.get("when") for item in miss_candidates)
                        else None
                    ),
                    debug_summary=message,
                )
            return make_facts(
                action="delete",
                status="noop",
                noop_kind="already_absent",
                scope="all" if keyword == "*" else None,
                debug_summary=message,
            )
        deleted = list(result.get("deleted_reminders") or [])
        if not deleted and result.get("reminder_id") and result.get("status") == "deleted":
            deleted = [result]
        items = [
            make_item(
                id=str(doc.get("reminder_id") or ""),
                title=str(doc.get("title") or ""),
                when=doc.get("next_trigger_time"),
            )
            for doc in deleted
            if isinstance(doc, dict)
        ]
        deleted_count = int(result.get("deleted_count") or 0)
        if deleted_count == 0 and items and result.get("status") == "deleted":
            deleted_count = len(items)
        return make_facts(
            action="delete",
            status="ok" if deleted_count > 0 else "empty",
            items=items,
            affected=deleted_count,
            scope="all" if result.get("keyword") == "*" else None,
            when_kind="trigger" if any(it.get("when") is not None for it in items) else None,
            debug_summary=message,
        )

    return None


def facts_list_from_batch_result(
    result: Dict[str, Any],
) -> Optional[List[Dict[str, Any]]]:
    """Map batch results to one structured fact record per operation."""
    if not isinstance(result, dict):
        return None
    sub_results = result.get("results")
    if not isinstance(sub_results, list) or not sub_results:
        return None
    facts_list: List[Dict[str, Any]] = []
    for item in sub_results:
        if not isinstance(item, dict):
            return None
        facts = facts_from_reminder_result(str(item.get("action") or ""), item)
        if facts is None:
            return None
        facts_list.append(facts)
    return facts_list


def facts_from_delivery_reminders(
    reminders: List[Dict[str, Any]],
    now_ts: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """本次触发的提醒文档 → deliver facts。

    直接吃权威文档（id/title/next_trigger_time 逐条对齐），不从展示用的
    metadata 字符串反推——合并触发的 title 是"；"拼接串、ids 与 titles 的
    顺序也无对齐保证，反推正是 #25 gate 抓过的那类形状错配。
    items = 本次触发全集，别的一律不进（#25 正向覆盖不变量）。
    """
    docs = [doc for doc in reminders or [] if isinstance(doc, dict)]
    if not docs:
        return None
    now = int(now_ts if now_ts is not None else time.time())
    items = [
        make_item(
            id=str(doc.get("reminder_id") or ""),
            title=str(doc.get("title") or ""),
            when=doc.get("next_trigger_time"),
            **_schedule_fields(doc),
            overdue_seconds=(
                now - int(doc.get("next_trigger_time"))
                if isinstance(doc.get("next_trigger_time"), int)
                and now - int(doc.get("next_trigger_time")) > 0
                else None
            ),
        )
        for doc in docs
    ]
    return make_facts(
        action="deliver",
        status="ok",
        items=items,
        affected=len(items),
        when_kind="trigger",
    )




def shadow_enabled() -> bool:
    return os.getenv("COKE_FACT_SHADOW", "1") == "1"


def shadow_check_reminders(facts: Dict[str, Any], dao) -> Dict[str, Any]:
    """用 DAO 独立复查 reminder 写操作的 facts。只比事实：存在性、标题、
    时间、状态。返回 {"match": bool, "mismatches": [...]}，调用方只记日志。"""
    mismatches: List[str] = []
    action = facts.get("action")
    if facts.get("status") == "noop" and facts.get("noop_kind") in (
        "ambiguous_target",
        "missing_new_value",
        "missing_clock",
        "missing_month_day",
    ):
        return {"match": True, "mismatches": []}
    for item in facts.get("items") or []:
        reminder_id = item.get("id")
        if not reminder_id:
            mismatches.append(f"item 缺 id，无法独立复查: {item.get('title')!r}")
            continue
        try:
            doc = dao.get_reminder_by_id(reminder_id)
        except Exception as exc:
            mismatches.append(f"复查 {reminder_id} 失败: {exc}")
            continue
        if action in ("create", "update"):
            if not doc:
                mismatches.append(f"{reminder_id} 在 DB 中不存在")
                continue
            if str(doc.get("title") or "") != item.get("title"):
                mismatches.append(
                    f"{reminder_id} title 不符: db={doc.get('title')!r} "
                    f"facts={item.get('title')!r}"
                )
            if "when" in item and doc.get("next_trigger_time") != item.get("when"):
                mismatches.append(
                    f"{reminder_id} when 不符: db={doc.get('next_trigger_time')!r} "
                    f"facts={item.get('when')!r}"
                )
        elif action == "delete":
            if doc and doc.get("status") == "active":
                mismatches.append(f"{reminder_id} 声称已删除但 DB 仍 active")
    return {"match": not mismatches, "mismatches": mismatches}


def log_shadow_report(
    source: str, facts: Dict[str, Any], report: Dict[str, Any]
) -> None:
    if report.get("match"):
        logger.info(
            "[FactShadow] MATCH source=%s action=%s status=%s items=%d",
            source,
            facts.get("action"),
            facts.get("status"),
            len(facts.get("items") or []),
        )
    else:
        logger.error(
            "[FactShadow] ALERT MISMATCH source=%s action=%s mismatches=%s",
            source,
            facts.get("action"),
            report.get("mismatches"),
        )
