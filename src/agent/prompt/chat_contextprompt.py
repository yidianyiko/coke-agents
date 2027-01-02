# -*- coding: utf-8 -*-

CONTEXTPROMPT_消息来源_用户消息 = """### Message Source
This is a real message from {user[platforms][wechat][nickname]} via {platform_name}. Always reply in the same language as the user's message (reply in natural, colloquial Chinese when the user writes in Chinese)."""

CONTEXTPROMPT_时间 = """### Current System Time
(24-hour format) {conversation[conversation_info][time_str]}"""

CONTEXTPROMPT_人物资料 = """### {character[platforms][wechat][nickname]} Details
{context_retrieve[character_global]}
{context_retrieve[character_private]}"""

CONTEXTPROMPT_用户资料 = """### {user[platforms][wechat][nickname]} Profile
{context_retrieve[user]}"""

CONTEXTPROMPT_当前的人物关系 = """### Relationship Between {character[platforms][wechat][nickname]} and {user[platforms][wechat][nickname]}
Description: {relation[relationship][description]}
Known real name of {user[platforms][wechat][nickname]}: {relation[user_info][realname]}
Nickname used for {user[platforms][wechat][nickname]}: {relation[user_info][hobbyname]}
Impression of {user[platforms][wechat][nickname]}: {relation[user_info][description]}
"""

CONTEXTPROMPT_最新聊天消息_双方 = """### Latest Message from {user[platforms][wechat][nickname]}
{conversation[conversation_info][input_messages_str]}

### Latest Reply from {character[platforms][wechat][nickname]}
{MultiModalResponses}"""


def get_style_directives_context(relation: dict, user_nickname: str) -> str:
    """Render explicit long-term speaking-style directives requested by the user."""
    directives = ((relation or {}).get("character_info") or {}).get(
        "style_directives"
    ) or []
    directives = [str(d).strip() for d in directives if str(d).strip()]
    if not directives:
        return ""

    lines = "\n".join(f"{i}. {d}" for i, d in enumerate(directives, 1))
    return f"""### {user_nickname}'s Speaking-Style Directives
These are explicit long-term style preferences requested directly by {user_nickname}:
{lines}
Note: Each directive above takes priority over the summarized attitude in Current Goals when they conflict."""
