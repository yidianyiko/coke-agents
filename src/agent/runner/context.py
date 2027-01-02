import sys

sys.path.append(".")
import time
from typing import Optional

from util.log_util import get_logger

logger = get_logger(__name__)

from bson import ObjectId

from agent.prompt.character import get_character_prompt
from agent.utils.identity import platform_nickname
from agent.utils.message_util import messages_to_str
from conf.config import CONF
from dao.conversation_dao import ConversationDAO
from dao.mongo import MongoDBBase
from util.time_util import date2str, timestamp2str

CHAT_HISTORY_LIMIT = int((CONF.get("chat") or {}).get("history_limit", 40))


def _recent_chat_history(chat_history, limit: int | None = None):
    """取最近 limit 条历史对话（保持时间顺序）"""
    if limit is None:
        limit = CHAT_HISTORY_LIMIT
    if not chat_history:
        return chat_history
    return chat_history[-limit:] if len(chat_history) > limit else chat_history


def _convert_objectid_to_str(obj):
    """
    递归将 dict 中的 ObjectId 转换为字符串

    确保 session_state 可以进行 JSON 序列化，用于 Agno Workflow 传递

    Args:
        obj: 任意对象（dict, list, ObjectId, 或其他）

    Returns:
        转换后的对象，所有 ObjectId 都被转换为字符串

    Requirements: 6.1
    """
    if isinstance(obj, ObjectId):
        return str(obj)
    elif isinstance(obj, dict):
        return {k: _convert_objectid_to_str(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_convert_objectid_to_str(item) for item in obj]
    else:
        return obj


def detect_repeated_input(input_messages, chat_history):
    """
    检测用户最近5条消息中是否有与当前消息完全相同的

    Args:
        input_messages: 当前待处理的消息列表
        chat_history: 历史对话列表

    Returns:
        tuple: (是否检测到重复, 重复的消息内容)
    """
    if not input_messages or not chat_history:
        return False, None

    current_msg = (input_messages[-1].get("message") or "").strip()
    current_user = input_messages[-1].get("from_user")

    if not current_msg:
        return False, None

    recent_user_msgs = []
    for msg in reversed(chat_history):
        if msg is None:
            continue
        if msg.get("from_user") == current_user:
            message_content = msg.get("message") or ""
            recent_user_msgs.append(message_content.strip())
            if len(recent_user_msgs) >= 5:
                break

    for old_msg in recent_user_msgs:
        if current_msg == old_msg:
            return True, current_msg

    return False, None


def get_recent_character_responses(chat_history, character_user_id, limit=5):
    """
    获取角色最近的回复内容

    Args:
        chat_history: 历史对话列表
        character_user_id: 角色的用户ID
        limit: 最多获取多少条

    Returns:
        list: 最近的回复内容列表
    """
    if not chat_history:
        return []

    recent_responses = []
    for msg in reversed(chat_history):
        if msg is None:
            continue
        if msg.get("from_user") == character_user_id:
            metadata = msg.get("metadata") or {}
            if isinstance(metadata, str):
                try:
                    import json as _json

                    metadata = _json.loads(metadata) or {}
                except Exception:
                    metadata = {}
            if metadata.get("code_authored"):
                continue
            content = (
                str(metadata.get("authored_content") or "").strip()
                or (msg.get("message") or "").strip()
            )
            if content and content not in recent_responses:
                recent_responses.append(content)
                if len(recent_responses) >= limit:
                    break

    return recent_responses


def detect_repeated_proactive_output(chat_history, character_user_id, limit=3):
    """
    检测角色最近的主动消息内容，用于防止主动消息重复

    Args:
        chat_history: 历史对话列表
        character_user_id: 角色的用户ID
        limit: 检查最近多少条角色消息

    Returns:
        str: 禁止重复的提示文本，如果没有历史消息则返回空字符串
    """
    recent_responses = get_recent_character_responses(
        chat_history, character_user_id, limit
    )

    if not recent_responses:
        return ""

    forbidden_list = "【你最近发送过的消息（严禁重复或发送类似内容）】\n"
    for i, resp in enumerate(recent_responses, 1):
        display_resp = resp[:100] + "..." if len(resp) > 100 else resp
        forbidden_list += f"{i}. 「{display_resp}」\n"

    return forbidden_list


def seconds_since_last_user_message(chat_history, user_id, now=None):
    """
    计算用户最近一条消息距今经过的秒数.

    用于主动消息的"陈旧保护"：若用户已长时间沉默，则不应把很久以前规划的
    主动话题原样发出（会翻出用户早已放下的旧话题，产生"怪味"）.

    Args:
        chat_history: 历史对话列表（每条含 from_user 及时间戳字段）
        user_id: 用户的内部 _id（字符串）；用户消息的 from_user 等于此值
        now: 当前 unix 秒级时间戳，默认取 time.time()

    Returns:
        int: 距用户最后一条消息的秒数；若无任何用户消息则返回 None
    """
    if now is None:
        now = int(time.time())
    if not chat_history:
        return None

    for msg in reversed(chat_history):
        if msg is None:
            continue
        if msg.get("from_user") != user_id:
            continue
        ts = msg.get("input_timestamp") or msg.get("handled_timestamp")
        if ts:
            return int(now) - int(ts)
    return None


def _resolve_user_timezone(user: Optional[dict]) -> str:
    """从 user 文档取时区，缺失或损坏时回落到默认时区。"""
    from util.timezone_util import DEFAULT_TIMEZONE, normalize_timezone

    normalized, _ = normalize_timezone((user or {}).get("timezone"))
    return normalized or DEFAULT_TIMEZONE


def _conversation_platform(conversation) -> str:
    """
    Platform of the conversation, for the access gate.

    Ported from coke-poke d50e444e. message_processor reads
    context["platform"] to decide whether the gate is enabled, but
    context_prepare never set it, so the gate always saw "" and every platform
    resolved to disabled. Dormant while access_control.enabled is false.
    """
    if not conversation:
        return ""
    return conversation.get("platform", "") or ""


def context_prepare(user, character, conversation):
    context = {
        "user": user,
        "character": character,
        "conversation": conversation,
        "platform": _conversation_platform(conversation),
    }

    if not user.get("_id") or not character.get("_id"):
        raise ValueError("Invalid user or character ID: _id cannot be None")

    character_name = character.get("name", "")
    file_based_prompt = get_character_prompt(character_name)
    if file_based_prompt:
        if "user_info" not in context["character"]:
            context["character"]["user_info"] = {}
        context["character"]["user_info"]["description"] = file_based_prompt
        logger.debug(f"[CharacterPrompt] 使用文件配置的提示词: {character_name}")

    mongo = MongoDBBase()
    relation = mongo.find_one(
        "relations", {"uid": str(user["_id"]), "cid": str(character["_id"])}
    )

    is_new_user = False
    if relation is None:
        is_new_user = True
        logger.info(f"[新用户检测] 首次对话，创建 relation")
        realtion_id = mongo.insert_one(
            "relations", get_default_relation(user, character, conversation["platform"])
        )
        relation = mongo.find_one("relations", {"_id": ObjectId(realtion_id)})

    if "chat_history" not in context["conversation"]["conversation_info"]:
        context["conversation"]["conversation_info"]["chat_history"] = []
    if "input_messages" not in context["conversation"]["conversation_info"]:
        context["conversation"]["conversation_info"]["input_messages"] = []

    if "photo_history" not in context["conversation"]["conversation_info"]:
        context["conversation"]["conversation_info"]["photo_history"] = []

    input_messages = context["conversation"]["conversation_info"].get(
        "input_messages", []
    )
    if input_messages and len(input_messages) > 0:
        context["input_timestamp"] = input_messages[0].get(
            "input_timestamp", int(time.time())
        )
    else:
        context["input_timestamp"] = int(time.time())

    if "future" not in context["conversation"]["conversation_info"]:
        context["conversation"]["conversation_info"]["future"] = {
            "timestamp": None,
            "action": None,
        }

    relationship = relation.setdefault("relationship", {})
    for retired_field in ("closeness", "trustness", "dislike"):
        relationship.pop(retired_field, None)

    if "status" not in relation["relationship"]:
        relation["relationship"]["status"] = "空闲"

    user_timezone = _resolve_user_timezone(user)
    context["user"]["timezone"] = user_timezone
    context["conversation"]["conversation_info"]["time_str"] = timestamp2str(
        int(time.time()), week=True, tz=user_timezone
    )

    chat_history = context["conversation"]["conversation_info"]["chat_history"]

    chatroom_name = context["conversation"].get("chatroom_name")
    if chatroom_name:
        group_config = CONF.get("ecloud", {}).get("group_chat", {})
        context_message_count = group_config.get("context_message_count", 10)

        conversation_dao = ConversationDAO()
        recent_group_messages = conversation_dao.get_recent_group_messages(
            chatroom_name, limit=context_message_count
        )

        if recent_group_messages:
            context["group_chat_context"] = messages_to_str(
                recent_group_messages, tz=user_timezone
            )
            logger.info(f"[群聊上下文] 加载了 {len(recent_group_messages)} 条群聊消息")
        else:
            context["group_chat_context"] = ""
    else:
        context["group_chat_context"] = ""

    recent_chat_history = _recent_chat_history(chat_history)
    context["conversation"]["conversation_info"]["chat_history_str"] = messages_to_str(
        recent_chat_history, tz=user_timezone
    )
    context["conversation"]["conversation_info"]["input_messages_str"] = (
        messages_to_str(
            context["conversation"]["conversation_info"]["input_messages"],
            tz=user_timezone,
        )
    )
    date_str = date2str(int(time.time()))
    news = mongo.find_one("dailynews", {"date": date_str, "cid": str(character["_id"])})
    if news is None:
        context["news_str"] = ""
    else:
        context["news_str"] = news.get("news", "")

    context["relation"] = relation

    context["is_new_user"] = is_new_user
    if is_new_user:
        logger.info("[新用户检测] is_new_user=True，将注入 onboarding 提示词")

    is_repeated, repeated_msg = detect_repeated_input(
        context["conversation"]["conversation_info"]["input_messages"],
        context["conversation"]["conversation_info"]["chat_history"],
    )
    if is_repeated:
        character_user_id = str(character["_id"])
        recent_responses = get_recent_character_responses(
            context["conversation"]["conversation_info"]["chat_history"],
            character_user_id,
            limit=5,
        )

        logger.info(f"[重复消息检测] 检测到用户重复消息: 「{repeated_msg}」")
        logger.info(f"[重复消息检测] 角色ID: {character_user_id}")
        logger.info(
            f"[重复消息检测] 角色最近的回复({len(recent_responses)}条): {recent_responses}"
        )

        said_list = ""
        if recent_responses:
            said_list = "\n你最近已经说过：\n"
            for resp in recent_responses:
                said_list += f"- 「{resp}」\n"

        context["repeated_input_notice"] = (
            f"【说明】用户这条消息「{repeated_msg}」和之前发过的一样。{said_list}"
            "这轮说点新的——从下面挑一件做，都算完成任务：\n"
            "- **她在问你要一个答案时，直接答她——回答追问不算重复**；"
            "说过的内容也照说，不许因为说过就绕开；\n"
            "- 顺着这句话往深处接一步（新的角度或新的问题）；\n"
            "- 换一个相关的新话题；\n"
            "- 简短收个尾（一两句就好）；\n"
            "- 什么都不说。"
        )
        logger.info(
            "[RepeatPrompt] hit=② list=%r",
            [r[:60] for r in recent_responses],
        )
        logger.info(f"[重复消息检测] 生成的提示: {context['repeated_input_notice']}")
    else:
        context["repeated_input_notice"] = ""


    context.setdefault("MultiModalResponses", [])

    character_user_id = str(character["_id"])
    context["proactive_forbidden_messages"] = detect_repeated_proactive_output(
        context["conversation"]["conversation_info"]["chat_history"],
        character_user_id,
        limit=3,
    )

    context.setdefault(
        "context_retrieve",
        {
            "character_global": "",
            "character_private": "",
            "user": "",
            "character_knowledge": "",
            "confirmed_reminders": "",
            "relevant_history": "",
        },
    )

    for key in (
        "InnerMonologue",
        "CharacterSettingQueryQuestion",
        "CharacterSettingQueryKeywords",
        "UserProfileQueryQuestion",
        "UserProfileQueryKeywords",
        "CharacterKnowledgeQueryQuestion",
        "CharacterKnowledgeQueryKeywords",
    ):
        context.setdefault(key, "")

    fill_identity_defaults(context)
    context["character"].setdefault(
        "user_info", {"description": "", "status": {"place": "未知", "action": "未知"}}
    )
    if "status" not in context["character"]["user_info"]:
        context["character"]["user_info"]["status"] = {
            "place": "未知",
            "action": "未知",
        }

    context["relation"].setdefault(
        "user_info", {"realname": "", "hobbyname": "", "description": ""}
    )
    context["relation"].setdefault(
        "character_info",
        {"longterm_purpose": "", "shortterm_purpose": "", "attitude": ""},
    )

    context = _convert_objectid_to_str(context)

    return context


_PLATFORM_DISPLAY_NAMES = {
    "wechat": "微信",
    "whatsapp": "WhatsApp",
    "telegram": "Telegram",
    "discord": "Discord",
    "feishu": "飞书",
    "terminal": "终端",
}


def platform_display_name(platform) -> str:
    """陌生平台照写它自己的名字——比硬安一个"微信"强。

    空平台落到"消息"：prompt 里是"通过{platform_name}发送给你"，
    填空串会读成病句。
    """
    if not platform:
        return "消息"
    return _PLATFORM_DISPLAY_NAMES.get(platform, platform)


def fill_identity_defaults(context: dict) -> dict:
    """保证 `platforms.wechat` 存在，且里面是**这轮会话真正的那个人**。

    线上每一条核心 prompt 都写死了 `{user[platforms][wechat][nickname]}`
    （chat_taskprompt.py 里 TASKPROMPT_微信对话/_语义理解/_总结/_未来_* 全是）。
    这里以前只是 `setdefault("wechat", {"id": "", "nickname": "用户"})`——
    足够让 str.format 不炸，但代价是 WhatsApp 用户在每一条 prompt 里都被
    叫成"用户"，她自己叫"角色"。不报错，只是她不知道在跟谁说话。

    所以缺 wechat 时，把当前会话平台的身份**镜像**进这个槽位，而不是去改
    8 条线上 prompt 的 format 键（那才是真的危险——线上已经有 str.format
    prompt 损坏的历史）。微信会话完全不受影响：有真身份时一个字都不动。
    """
    platform = (context.get("conversation") or {}).get("platform") or ""

    context["platform_name"] = platform_display_name(platform)

    context["user"].setdefault("platforms", {})
    _mirror_into_wechat_slot(context["user"], platform, "用户")

    context["character"].setdefault("platforms", {})
    _mirror_into_wechat_slot(context["character"], platform, "角色")

    return context


def _mirror_into_wechat_slot(entity: dict, platform: str, placeholder: str) -> None:
    platforms = entity["platforms"]
    if platforms.get("wechat"):
        return

    source = platforms.get(platform) or {}
    platforms["wechat"] = {
        "id": source.get("id", ""),
        "nickname": platform_nickname(entity, platform, default=placeholder),
    }




def get_default_relation(user, character, platform):
    return {
        "uid": str(user["_id"]),
        "cid": str(character["_id"]),
        "user_info": {
            "realname": "",
            "hobbyname": "",
            "description": "在微信上认识的朋友",
        },
        "character_info": {
            "longterm_purpose": "帮用户实现他们想实现的生活目标（比如日程管理，定期提醒等），在用户需要完成目标时督促他，关心并用户的生活（吃饭，喝水等），也在用户低落时给予鼓励.",
            "shortterm_purpose": "随便认识一下这位朋友，少量闲聊，不聊也行",
            "attitude": "略微好奇",
            "status": "空闲",
        },
        "relationship": {
            "description": "在微信上认识的朋友",
        },
    }
