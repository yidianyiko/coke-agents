# -*- coding: utf-8 -*-
"""
Context Retrieve Tool for Agno Agent

This tool provides vector search capabilities for retrieving:
- Character global settings (角色全局人物设定)
- Character private settings (角色私有设定)
- User profile (用户个人设定)
- Character knowledge (角色知识)
- User reminders (用户待办提醒)

Requirements: 3.1
"""

from typing import Optional

from dao.mongo import MongoDBBase, metadata_query
from util.embedding_util import embedding_by_aliyun
from util.log_util import get_logger

logger = get_logger(__name__)


def _merge_results_embedding(
    merged_results: dict, results: list, bar_min: float, bar_max: float, weight: float
) -> dict:
    """
    Merge embedding search results with weighted scoring.

    Args:
        merged_results: Existing merged results dict
        results: New results to merge
        bar_min: Minimum similarity threshold
        bar_max: Maximum similarity threshold
        weight: Weight factor for scoring

    Returns:
        Updated merged results dict
    """
    for result in results:
        if result["similarity"] > bar_max:
            result["similarity"] = bar_max
        if result["similarity"] < bar_min:
            continue

        result_weight = weight * (result["similarity"] - bar_min) / (bar_max - bar_min)

        result_id = str(result["_id"])
        if result_id not in merged_results:
            merged_results[result_id] = {
                "_id": result_id,
                "key": result["key"],
                "value": result["value"],
                "similarity": result["similarity"],
                "weight": result_weight,
            }
        else:
            merged_results[result_id]["weight"] += result_weight

    return merged_results


def _merge_results_text(
    merged_results: dict, results: list, total_weight: float
) -> dict:
    """
    Merge text/keyword search results with weighted scoring.

    Args:
        merged_results: Existing merged results dict
        results: New results to merge
        total_weight: Total weight to distribute among results

    Returns:
        Updated merged results dict
    """
    if len(results) == 0:
        return merged_results

    result_weight = total_weight / len(results)

    for result in results:
        result_id = str(result["_id"])
        if result_id not in merged_results:
            merged_results[result_id] = {
                "_id": result_id,
                "key": result["key"],
                "value": result["value"],
                "weight": result_weight,
            }
        else:
            merged_results[result_id]["weight"] += result_weight

    return merged_results


def _top_n(results: dict, n: int, photo_prefix: bool = False) -> str:
    """
    Get top N results sorted by weight and format as string.

    Args:
        results: Dict of results with weight scores
        n: Number of top results to return
        photo_prefix: Whether to add photo prefix to results

    Returns:
        Formatted string of top N results
    """
    sorted_items = sorted(results.items(), key=lambda x: x[1]["weight"], reverse=True)

    top_n_results = [item[1] for item in sorted_items[:n]]

    top_n_str_list = []
    for result in top_n_results:
        line = str(result["key"] + "：" + result["value"]).strip()
        if photo_prefix:
            line = "「照片" + str(result["_id"]) + "」" + line
        top_n_str_list.append(line)

    return "\n".join(top_n_str_list)


def _memory_scope(
    memory_type: str, character_id: str, user_id: Optional[str]
) -> Optional[dict]:
    """Keep user-owned memories scoped to the current character and owner."""
    if not character_id or (memory_type != "character_global" and not user_id):
        logger.warning("Skipping %s memory search with incomplete scope", memory_type)
        return None
    return {
        "type": memory_type,
        "cid": character_id,
        "uid": None if memory_type == "character_global" else user_id,
    }


def _search_embeddings(
    mongo: MongoDBBase,
    query_question: str,
    query_keywords: str,
    metadata_type: str,
    character_id: str,
    user_id: Optional[str] = None,
    top_k: int = 8,
    result_limit: int = 6,
) -> str:
    """
    Perform vector and keyword search for embeddings.

    Args:
        mongo: MongoDB connection
        query_question: Question for vector search
        query_keywords: Keywords for text search (comma-separated)
        metadata_type: Type of embedding (character_global, character_private, user, character_knowledge)
        character_id: Character ID
        user_id: Owner ID for per-user memories
        top_k: Number of results for vector search
        result_limit: Final number of results to return

    Returns:
        Formatted string of search results
    """
    merged_results = {}

    if not query_question or query_question == "空":
        return ""

    metadata_filter = _memory_scope(metadata_type, character_id, user_id)
    if metadata_filter is None:
        return ""
    scope_query = metadata_query(metadata_filter)

    emb_query = embedding_by_aliyun(query_question)
    results = mongo.vector_search(
        "embeddings",
        query_embedding=emb_query,
        embedding_field="key_embedding",
        metadata_filters=metadata_filter,
        top_k=top_k,
    )
    merged_results = _merge_results_embedding(merged_results, results, 0.3, 1, 0.7)

    results = mongo.vector_search(
        "embeddings",
        query_embedding=emb_query,
        embedding_field="value_embedding",
        metadata_filters=metadata_filter,
        top_k=top_k,
    )
    merged_results = _merge_results_embedding(merged_results, results, 0.3, 1, 0.3)

    if query_keywords:
        for keyword in str(query_keywords).split(","):
            keyword = keyword.strip()
            if not keyword:
                continue
            keyword_results = mongo.find_many(
                "embeddings",
                query={**scope_query, "key": {"$in": [keyword]}},
                limit=5,
            )
            merged_results = _merge_results_text(merged_results, keyword_results, 1)

    if query_keywords:
        for keyword in str(query_keywords).split(","):
            keyword = keyword.strip()
            if not keyword:
                continue
            keyword_results = mongo.find_many(
                "embeddings",
                query={**scope_query, "value": {"$in": [keyword]}},
                limit=5,
            )
            merged_results = _merge_results_text(merged_results, keyword_results, 1)

    return _top_n(merged_results, result_limit)


def _search_chat_history(
    mongo: MongoDBBase,
    query_question: str,
    query_keywords: str,
    character_id: str,
    user_id: str,
    top_k: int = 15,
    result_limit: int = 10,
) -> str:
    """
    Search for semantically relevant chat history messages.

    Args:
        mongo: MongoDB connection
        query_question: Question for vector search
        query_keywords: Keywords for text search (comma-separated)
        character_id: Character ID
        user_id: User ID
        top_k: Number of results for vector search
        result_limit: Final number of results to return

    Returns:
        Formatted string of relevant chat history messages
    """
    merged_results = {}

    if not query_question and not query_keywords:
        return ""

    metadata_filter = _memory_scope("chat_history", character_id, user_id)
    if metadata_filter is None:
        return ""
    scope_query = metadata_query(metadata_filter)

    if query_question:
        emb_query = embedding_by_aliyun(query_question)
        if emb_query:
            results = mongo.vector_search(
                "embeddings",
                query_embedding=emb_query,
                embedding_field="key_embedding",
                metadata_filters=metadata_filter,
                top_k=top_k,
            )
            merged_results = _merge_results_embedding(
                merged_results, results, 0.4, 1, 0.8
            )

    if query_keywords:
        for keyword in str(query_keywords).split(","):
            keyword = keyword.strip()
            if not keyword:
                continue
            keyword_results = mongo.find_many(
                "embeddings",
                query={
                    **scope_query,
                    "key": {"$regex": keyword, "$options": "i"},
                },
                limit=5,
            )
            merged_results = _merge_results_text(merged_results, keyword_results, 0.5)

    sorted_items = sorted(
        merged_results.items(), key=lambda x: x[1]["weight"], reverse=True
    )

    top_n_results = [item[1] for item in sorted_items[:result_limit]]

    result_lines = []
    for result in top_n_results:
        message = str(result["value"]).strip()
        if message:
            result_lines.append(f"- {message}")

    return "\n".join(result_lines)


def build_reminders_projection(user_id: str, timezone=None) -> str:
    """待办投影（纯 DAO 毫秒级，不需要任何 key）。

    从 context_retrieve_tool 抽出（Duoduo ba8d0177 裁定 A）：投影原被绑在
    need_context_retrieve 上——"要不要去找相关历史"和"她手上有哪些事"是
    两件事，被塞进了同一个开关，ack/闲聊轮（skip 轮）投影为空，8.1 的
    自编倒计时正住在那种轮里（材料没送到病灶）。解耦后 prepare_workflow
    的 skip 分支也调这里，投影每个 user 轮在场；投递轮照旧不给
    （chat 侧 reminders_context_for_source 的排除不动）。
    """
    import time

    from dao.reminder_dao import ReminderDAO
    from util.rrule_util import format_rrule_label
    from util.time_util import format_time_friendly

    reminder_dao = ReminderDAO()
    current_time = int(time.time())
    try:
        all_reminders = reminder_dao.find_reminders_by_user(user_id, status="active")

        lines = []
        for c in all_reminders[:30]:
            t = str(c.get("title") or "")
            ts = int(c.get("next_trigger_time", 0) or 0)

            if ts <= current_time:
                continue

            time_str = format_time_friendly(ts, tz=timezone) if ts > 0 else ""
            line = t
            if time_str:
                line = line + " · " + time_str
                remaining_s = ts - current_time
                if remaining_s < 60:
                    line = line + "（马上就到）"
                elif remaining_s < 2 * 3600:
                    minutes = round(remaining_s / 60)
                    if minutes >= 60:
                        hours = minutes // 60
                        rest = minutes % 60
                        phrase = f"{hours}小时" + (f"{rest}分钟" if rest else "")
                    else:
                        phrase = f"{minutes}分钟"
                    line = line + f"（还有约{phrase}）"
            rrule_str = c.get("rrule")
            if rrule_str:
                label = format_rrule_label(str(rrule_str))
                if label:
                    line += " · " + label
                count = c.get("triggered_count")
                if isinstance(count, int):
                    line += f" · 已触发{count}次"
            lines.append(line)
        return "\n".join(lines)
    finally:
        reminder_dao.close()


def _fail_soft(section: str, fn):
    """单段检索失败只丢该段（记警告），不连坐其他段。

    电池 5.5 复红根因：外层大 try 里第一段 embeddings 因缺 DASHSCOPE key
    抛错，整个工具直接失败——**纯 DAO、不需要任何 key 的 confirmed_
    reminders 段被无关故障连坐**，待办提醒投影在本地栈上恒为空：给模型
    的待办上下文、5.5 强制派查询的标题词表，全被饿死。"""
    try:
        return fn()
    except Exception as exc:
        logger.warning("context_retrieve 段 %s 失败（fail-soft）: %s", section, exc)
        return ""


def context_retrieve_tool(
    character_setting_query: str = "",
    character_setting_keywords: str = "",
    user_profile_query: str = "",
    user_profile_keywords: str = "",
    character_knowledge_query: str = "",
    character_knowledge_keywords: str = "",
    chat_history_query: str = "",
    chat_history_keywords: str = "",
    character_id: str = "",
    user_id: str = "",
    timezone: Optional[str] = None,
) -> dict:
    """
    向量检索工具，检索角色全局设定、角色私有设定、用户资料、角色知识、相关历史对话

    Args:
        character_setting_query: 角色设定检索问题
        character_setting_keywords: 角色设定检索关键词（逗号分隔）
        user_profile_query: 用户资料检索问题
        user_profile_keywords: 用户资料检索关键词（逗号分隔）
        character_knowledge_query: 角色知识检索问题
        character_knowledge_keywords: 角色知识检索关键词（逗号分隔）
        chat_history_query: 历史对话检索问题
        chat_history_keywords: 历史对话检索关键词（逗号分隔）
        character_id: 角色ID
        user_id: 用户ID
        timezone: 用户的 IANA 时区名，用于渲染待办提醒的时间.
            为 None 时回落到默认时区（调用方从 session_state 传入，
            这里不查库，避免在热路径上增加一次 Mongo 查询）

    Returns:
        检索结果 dict，包含 character_global, character_private, user, character_knowledge, confirmed_reminders, relevant_history 字段
    """
    mongo = MongoDBBase()

    return_resp = {
        "character_global": "",
        "character_private": "",
        "user": "",
        "character_knowledge": "",
        "confirmed_reminders": "",
        "relevant_history": "",
    }

    try:
        return_resp["character_global"] = _fail_soft(
            "character_global",
            lambda: _search_embeddings(
                mongo=mongo,
                query_question=character_setting_query,
                query_keywords=character_setting_keywords,
                metadata_type="character_global",
                character_id=character_id,
                user_id=None,
                top_k=8,
                result_limit=6,
            ),
        )

        return_resp["character_private"] = _fail_soft(
            "character_private",
            lambda: _search_embeddings(
                mongo=mongo,
                query_question=character_setting_query,
                query_keywords=character_setting_keywords,
                metadata_type="character_private",
                character_id=character_id,
                user_id=user_id,
                top_k=8,
                result_limit=6,
            ),
        )

        return_resp["user"] = _fail_soft(
            "user",
            lambda: _search_embeddings(
                mongo=mongo,
                query_question=user_profile_query,
                query_keywords=user_profile_keywords,
                metadata_type="user",
                character_id=character_id,
                user_id=user_id,
                top_k=8,
                result_limit=6,
            ),
        )

        return_resp["character_knowledge"] = _fail_soft(
            "character_knowledge",
            lambda: _search_embeddings(
                mongo=mongo,
                query_question=character_knowledge_query,
                query_keywords=character_knowledge_keywords,
                metadata_type="character_knowledge",
                character_id=character_id,
                user_id=user_id,
                top_k=8,
                result_limit=6,
            ),
        )

        if chat_history_query or chat_history_keywords:
            return_resp["relevant_history"] = _fail_soft(
                "relevant_history",
                lambda: _search_chat_history(
                    mongo=mongo,
                    query_question=chat_history_query,
                    query_keywords=chat_history_keywords,
                    character_id=character_id,
                    user_id=user_id,
                    top_k=15,
                    result_limit=10,
                ),
            )
            logger.info("Retrieved relevant history messages")

        try:
            return_resp["confirmed_reminders"] = build_reminders_projection(
                user_id, timezone
            )
        except Exception as e:
            logger.warning(f"Failed to retrieve reminders: {e}")

    except Exception as e:
        logger.error(f"Error in context_retrieve_tool: {e}")
        raise

    return return_resp
