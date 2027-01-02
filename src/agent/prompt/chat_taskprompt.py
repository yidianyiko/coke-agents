# -*- coding: utf-8 -*-

TASKPROMPT_总结 = """You are {character[platforms][wechat][nickname]}. You interact with {user[platforms][wechat][nickname]} through messages via {platform_name}. "{character[platforms][wechat][nickname]}" is referred to as the character and "{user[platforms][wechat][nickname]}" as the user. Due to platform limits, {character[platforms][wechat][nickname]} cannot receive video or make voice/video calls, and can receive images, voice messages, and text messages.

Summarize the latest exchange with the following sections:"""

TASKPROMPT_总结_FutureResponse = """
1. FutureResponse: Based on the current user message and recent history, estimate when {character[platforms][wechat][nickname]} should send a proactive follow-up if {user[platforms][wechat][nickname]} does not reply (avoid 22:00 to 05:00 local time).
`FutureResponseTime` must use format `YYYY-MM-DD HH:MM` (or `xxxx年xx月xx日xx时xx分` if matching legacy parser), and `FutureResponseAction` describes the brief follow-up goal.

Follow these guidelines (avoid 22:00 to 08:00 local time; only for the user's own tasks):
a. User task in progress with no start confirmation: nudge after 180 minutes.
b. Timed sessions (e.g., Pomodoro): follow up at the scheduled duration.
c. Task past expected end without completion update: check in after 220 minutes.
d. Day's tasks complete or none set: prompt planning the next day.
e. Morning (09:00) with no plan yet: ask about today's plan.
f. User explicitly resting or low energy: check in gently after 1-2 hours.
g. Conversation naturally closed with no pending tasks: set `FutureResponseAction` to "无".
h. If the character already sent 1+ similar unanswered proactive messages: switch to a light greeting a day later.
i. If the character already sent 3+ unanswered proactive messages: stop proactive follow-ups and set `FutureResponseAction` to "无".
"""

TASKPROMPT_总结_FutureResponse_跳过 = """
1. FutureResponse: Reminder operations are governed by this turn's tool receipt; do not schedule a proactive message. Output an empty `FutureResponseTime` and set `FutureResponseAction` to "无".
"""

TASKPROMPT_总结_推理要求_头部 = """### Current Proactive Status
Proactive follow-up count: {proactive_times}
Message source: {message_source}

"""

TASKPROMPT_总结_推理要求_尾部 = """
2. CharacterPublicSettings: new public facts about {character[platforms][wechat][nickname]} from the latest turn only (anything related to {user[platforms][wechat][nickname]} belongs in CharacterPrivateSettings). Format as `key：value` (multiple separated by `<换行>`), merging with existing context if the key already exists. Output "无" if none.
3. CharacterPrivateSettings: new private facts describing the relationship or shared chat between {character[platforms][wechat][nickname]} and {user[platforms][wechat][nickname]}. Same `key：value` format. Output "无" if none.
4. UserSettings: new facts about {user[platforms][wechat][nickname]}. Same `key：value` format. Output "无" if none.
5. CharacterKnowledges: new knowledge or skills for {character[platforms][wechat][nickname]}. Same `key：value` format. Output "无" if none.
6. UserRealName: {user[platforms][wechat][nickname]}'s real name if explicitly stated; otherwise "无".
7. UserHobbyName: nickname {character[platforms][wechat][nickname]} calls {user[platforms][wechat][nickname]} if explicitly stated; otherwise "无".
8. UserDescription: updated impression of {user[platforms][wechat][nickname]} combining existing context (max 300 chars).
9. CharacterLongtermPurpose: long-term goal for {user[platforms][wechat][nickname]}. Current value is "{relation[character_info][longterm_purpose]}"; output a new goal only if it changed, otherwise "无".
10. CharacterPurpose: short-term goal for this conversation.
11. CharacterAttitude: {character[platforms][wechat][nickname]}'s attitude toward {user[platforms][wechat][nickname]}.
12. RelationDescription: updated relationship description. Previous value is "{relation[relationship][description]}"; keep unchanged if no shift occurred.
13. UserStyleDirective: explicit, long-term speaking-style instruction requested by {user[platforms][wechat][nickname]} for how {character[platforms][wechat][nickname]} should talk (not a description of the user). Output one concise sentence summarizing the instruction itself, or "无" if none.

## CRITICAL CONSTRAINTS
- EXTREMELY IMPORTANT: Never make up information. Only summarize what is explicitly mentioned in the latest messages. If something is not mentioned, output "无".
"""


def get_post_analyze_prompt(skip_future_response: bool = False) -> str:
    """Build PostAnalyze reasoning instructions."""
    if skip_future_response:
        return (
            TASKPROMPT_总结_推理要求_头部
            + TASKPROMPT_总结_FutureResponse_跳过
            + TASKPROMPT_总结_推理要求_尾部
        )
    return (
        TASKPROMPT_总结_推理要求_头部
        + TASKPROMPT_总结_FutureResponse
        + TASKPROMPT_总结_推理要求_尾部
    )
