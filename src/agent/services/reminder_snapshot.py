# -*- coding: utf-8 -*-
"""本轮活跃提醒快照（Duoduo notes/delete-by-id-design.md §二/§三/§七）。

病根：按描述删=模型看不见库还要猜一个能命中的词，猜错就删错（2026-08-12
五 P0 同根）。新形状：**先把清单给它看，它挑一条，代码只验"这个 id 在
本轮给它看过的快照里"——这是证据（我给它看过），不是猜。**

判据写死的三处（§三）：
- id 用**身份不用位置**：真实 reminder_id 的 8 位短前缀；本轮内前缀
  冲突（极低概率）→ 该条给完整 id。序号是位置，位置会漂=又一次猜。
- 快照=本轮输入聚合之后、模型调用之前取一次，绑 logical_turn_key。
- 清单取不到 → 调用方拒绝执行+如实说，**绝不回退按 keyword**。

摆法四条规矩（§七）：全列不静默截断；给事实不给禁令；不写"怎么选"
（歧义是还给模型的判断，Eva 规则）；空清单也出块（缺席等于沉默，
沉默必然收获废话）。
"""

from typing import Any, Dict, List, Optional

from util.log_util import get_logger
from util.rrule_util import format_rrule_label
from util.time_util import format_time_friendly

logger = get_logger(__name__)

_SHORT_ID_LEN = 8


def build_snapshot(
    active_reminders: List[dict], turn_key: str, tz_name: Optional[str]
) -> Dict[str, Any]:
    """活跃提醒 → {"turn_key", "entries": {给模型看的id: 完整reminder_id},
    "block": 事实块文本}。

    entries 的键就是块里方括号中的 id：默认 8 位前缀；同轮前缀冲突的
    那几条给完整 id（身份仍然是身份，只是写全）。
    """
    active_reminders = sorted(
        active_reminders,
        key=lambda doc: (
            doc.get("next_trigger_time") is None,
            doc.get("next_trigger_time") or 0,
            str(doc.get("reminder_id") or ""),
        ),
    )
    prefix_count: Dict[str, int] = {}
    for doc in active_reminders:
        full = str(doc.get("reminder_id") or "")
        prefix = full[:_SHORT_ID_LEN]
        prefix_count[prefix] = prefix_count.get(prefix, 0) + 1

    entries: Dict[str, str] = {}
    items: List[Dict[str, Any]] = []
    lines: List[str] = []
    for doc in active_reminders:
        full = str(doc.get("reminder_id") or "")
        if not full:
            continue
        prefix = full[:_SHORT_ID_LEN]
        shown = full if prefix_count.get(prefix, 0) > 1 else prefix
        entries[shown] = full
        title = str(doc.get("title") or "").strip()
        when_ts = doc.get("next_trigger_time")
        rrule_str = doc.get("rrule")
        parts = []
        if rrule_str:
            parts.append(format_rrule_label(str(rrule_str)))
        if when_ts:
            try:
                parts.append(format_time_friendly(int(when_ts), tz=tz_name))
            except Exception:
                pass
        when_str = " ".join(parts) if parts else "待安排"
        lines.append(f"- [{shown}] {title} —— {when_str}")
        items.append(
            {
                "id": shown,
                "reminder_id": full,
                "title": title,
                "when": when_ts,
                "rrule": rrule_str,
                "time_kind": doc.get("time_kind"),
            }
        )

    header = "### 她现在挂着的提醒（本轮快照，用于指认要操作哪一条）"
    cost = (
        "删除会把这条收走，它不再提醒你；改期之后原来那个时刻不再响；"
        "删除可在 10 分钟内撤回。"
        "分不清她指哪一条时，用 ask_which 问一句再动手。"
    )
    if lines:
        block = (
            header
            + "\n"
            + "\n".join(lines)
            + "\n能操作（删除/修改）的只有上面这些编号；"
            "她问现在有哪些提醒时，以查询工具的结果为准。\n" + cost
        )
    else:
        block = header + "\n现在没有挂着的提醒。"

    return {
        "turn_key": str(turn_key or ""),
        "entries": entries,
        "items": items,
        "block": block,
    }


def resolve_snapshot_id(
    snapshot: Optional[dict], given_id: Optional[str]
) -> Optional[str]:
    """模型给的 id → 完整 reminder_id；不在本轮快照里 → None（调用方
    拒绝并如实说"我没找到你说的那条"——不是"已经不存在"，46d3383 闸）。"""
    if not isinstance(snapshot, dict):
        return None
    given = str(given_id or "").strip().strip("[]")
    if not given:
        return None
    entries = snapshot.get("entries") or {}
    if given in entries:
        return entries[given]
    hits = {full for full in entries.values() if full.startswith(given)}
    if len(hits) == 1:
        return next(iter(hits))
    return None
