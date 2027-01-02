# -*- coding: utf-8 -*-
"""逻辑轮身份（turn_key）——一套下放变一套上收（Duoduo 57412c9a 裁定）。

轮身份=这轮吃进了哪些输入消息，不是墙上时钟。推导与 reminder/service.py
的 `_logical_turn_provenance` 逐字同源（sha256(source_message_ids 拼接)[:24]，
空回退 input_timestamps）——**推导不变 ⇒ 同材料同哈希 ⇒ 既有 reminders
文档零迁移可 join**。铸造点上收到 runner 输入聚合处（全链唯一），下游
（[SlotSub]/[SlotSubStats]/[SlotDelivery]/[AssertionLeg]/[TurnEnd]/提醒
写入）一律消费，不自铸。

reminder 触发轮补定义（设计定稿）：输入是系统合成消息，无 source_message_
ids——材料=reminder_id + 本次触发时刻。**同一条重复提醒每次触发是不同的
轮**，材料里必须有触发时刻；否则回退分支会给所有触发轮同一个 key。
"""

import hashlib
from typing import Optional


def _digest(material: str) -> str:
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:24]


def compute_turn_identity(
    session_state: dict,
    message_source: str = "user",
    metadata: Optional[dict] = None,
    turn_ts: Optional[int] = None,
) -> dict:
    """返回 {source_message_ids, logical_turn_key}。纯函数，不写状态。"""
    conversation_info = (
        (session_state or {}).get("conversation", {}).get("conversation_info", {})
    )
    refs = []
    for message in conversation_info.get("input_messages") or []:
        if not isinstance(message, dict):
            continue
        source_id = (
            message.get("_id")
            or message.get("message_id")
            or message.get("source_message_id")
        )
        if source_id is not None:
            refs.append(str(source_id))

    if refs:
        material = "|".join(refs)
    elif message_source == "reminder":
        reminder_id = str((metadata or {}).get("reminder_id") or "")
        material = (
            f"reminder:{reminder_id}:{int(turn_ts)}"
            if reminder_id and turn_ts
            else ""
        )
    else:
        material = "|".join(
            str(message.get("input_timestamp") or "")
            for message in conversation_info.get("input_messages") or []
            if isinstance(message, dict)
        )
    return {
        "source_message_ids": refs,
        "logical_turn_key": _digest(material) if material else "",
    }


def stamp_turn_identity(
    session_state: dict,
    message_source: str = "user",
    metadata: Optional[dict] = None,
    turn_ts: Optional[int] = None,
) -> str:
    """铸造并盖章到 session_state。返回 turn_key（空串=材料不足）。"""
    identity = compute_turn_identity(
        session_state, message_source, metadata, turn_ts
    )
    session_state["logical_turn_key"] = identity["logical_turn_key"]
    session_state["turn_source_message_ids"] = identity["source_message_ids"]
    return identity["logical_turn_key"]
