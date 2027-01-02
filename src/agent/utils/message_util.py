import sys

sys.path.append(".")
import time
import traceback
from typing import Optional

from util.log_util import get_logger

logger = get_logger(__name__)

from bson import ObjectId

from dao.mongo import MongoDBBase
from dao.user_dao import UserDAO
from util.message_log_util import format_std_message_for_log, should_log_message_content
from util.time_util import get_message_timestamp, safe_timestamp_compare, timestamp2str


def messages_to_str(
    messages: list, language: str = "cn", *, tz: Optional[str] = None
) -> str:
    """Render chat history lines.

    tz is the conversation user's IANA timezone; None falls back to
    DEFAULT_TIMEZONE, which is the pre-timezone-feature behaviour.
    """
    if len(messages) == 0:
        return ""

    messages_str_lines = []
    for message in messages:
        messages_str_lines.append(message_to_str(message, language, tz=tz))

    return "\n".join(messages_str_lines)


def message_to_str(
    message: dict, language: str = "cn", *, tz: Optional[str] = None
) -> str:
    try:
        message_type = message.get("message_type", "text")
        if message_type in ["text", "voice"]:
            return normal_message_to_str(message, language=language, tz=tz)
        if message_type in ["reference"]:
            return reference_message_to_str(message, language=language, tz=tz)
        if message_type in ["image"]:
            return image_message_to_str(message, language=language, tz=tz)
    except Exception:
        logger.error(traceback.format_exc())
        return ""
    return ""


def _resolve_talker_name(talker, message):
    platform = message.get("platform")
    default_name = message.get("from_user") or "未知用户"
    if not isinstance(talker, dict) or talker is None:
        return default_name
    platforms = talker.get("platforms")
    if isinstance(platforms, dict):
        pinfo = platforms.get(platform)
        if isinstance(pinfo, dict):
            nickname = pinfo.get("nickname")
            if nickname:
                return nickname
    nickname = talker.get("nickname")
    if nickname:
        return nickname
    return default_name


def normal_message_to_str(
    message: dict, language: str = "cn", *, tz: Optional[str] = None
) -> str:
    if "input_timestamp" in message:
        message_time = get_message_timestamp(message)
    elif "expect_output_timestamp" in message:
        if not safe_timestamp_compare(
            message["expect_output_timestamp"], int(time.time()), default_result=False
        ):
            return ""
        message_time = get_message_timestamp(message)
    else:
        message_time = int(time.time())

    user_dao = UserDAO()
    from_user = message.get("from_user")
    talker = user_dao.get_user_by_id(from_user) if from_user else None
    talker_name = _resolve_talker_name(talker, message)
    time_str = timestamp2str(message_time, tz=tz)

    if language == "cn":
        message_type_map = {"text": "文本", "voice": "语音"}
        message_type_str = "文本"
        msg_type = message.get("message_type", "text")
        if msg_type in message_type_map:
            message_type_str = message_type_map[msg_type]

    message_content = message.get("message", "") or ""
    return (
        "（"
        + time_str
        + " "
        + talker_name
        + "发来了"
        + message_type_str
        + "消息）"
        + message_content
    )


def reference_message_to_str(
    message: dict, language: str = "cn", *, tz: Optional[str] = None
) -> str:
    if "input_timestamp" in message:
        message_time = get_message_timestamp(message)
    elif "expect_output_timestamp" in message:
        if not safe_timestamp_compare(
            message["expect_output_timestamp"], int(time.time()), default_result=False
        ):
            return ""
        message_time = get_message_timestamp(message)
    else:
        message_time = int(time.time())

    user_dao = UserDAO()
    from_user = message.get("from_user")
    talker = user_dao.get_user_by_id(from_user) if from_user else None
    talker_name = _resolve_talker_name(talker, message)
    time_str = timestamp2str(message_time, tz=tz)

    message_content = message.get("message", "") or ""
    metadata = message.get("metadata", {})
    reference = metadata.get("reference", {})
    reference_user = reference.get("user", "")
    reference_text = reference.get("text", "")
    return (
        "（"
        + time_str
        + " "
        + talker_name
        + "发来了一条引用消息）"
        + message_content
        + "「引用了"
        + reference_user
        + "的消息："
        + reference_text
        + "」"
    )


def image_message_to_str(
    message: dict, language: str = "cn", *, tz: Optional[str] = None
) -> str:
    if "input_timestamp" in message:
        message_time = get_message_timestamp(message)
    elif "expect_output_timestamp" in message:
        if not safe_timestamp_compare(
            message["expect_output_timestamp"], int(time.time()), default_result=False
        ):
            return ""
        message_time = get_message_timestamp(message)
    else:
        message_time = int(time.time())

    user_dao = UserDAO()
    from_user = message.get("from_user")
    talker = user_dao.get_user_by_id(from_user) if from_user else None
    talker_name = _resolve_talker_name(talker, message)
    time_str = timestamp2str(message_time, tz=tz)

    mongo = MongoDBBase()
    image_str = ""

    message_content = message.get("message", "") or ""
    if str(message_content).startswith(("「", "照片")) == True:
        image_id = str(message_content).replace("「", "")
        image_id = image_id.replace("」", "")
        image_id = image_id.replace("照片", "", 1)

        image = mongo.get_vector_by_id("embeddings", image_id)

        if image is not None:
            image_str = image["key"] + "：" + image["value"]

    return (
        "（"
        + time_str
        + " "
        + talker_name
        + "发来了一条图片消息）"
        + message_content
        + "."
        + image_str
    )




def send_message_via_context(
    context, message, message_type="text", expect_output_timestamp=None, metadata=None
):
    """
    通过 context 发送消息，自动从 inputmessage 复制 metadata

    Args:
        context: 上下文信息
        message: 消息内容
        message_type: 消息类型
        expect_output_timestamp: 预期输出时间戳
        metadata: 额外的 metadata（会与 inputmessage 的 metadata 合并）
    """
    if metadata is None:
        metadata = {}

    input_messages = (
        context.get("conversation", {})
        .get("conversation_info", {})
        .get("input_messages", [])
    )
    if input_messages and len(input_messages) > 0:
        first_input = input_messages[0]
        input_metadata = first_input.get("metadata", {})
        metadata = {**input_metadata, **metadata}

    return send_message(
        platform=context["conversation"]["platform"],
        from_user=str(context["character"]["_id"]),
        to_user=str(context["user"]["_id"]),
        chatroom_name=context["conversation"]["chatroom_name"],
        message=message,
        message_type=message_type,
        status="pending",
        expect_output_timestamp=expect_output_timestamp,
        metadata=metadata,
        source="reminder" if context.get("message_source") == "reminder" else None,
    )


def send_message(
    platform,
    from_user,
    to_user,
    chatroom_name,
    message,
    message_type="text",
    status="pending",
    expect_output_timestamp=None,
    metadata=None,
    *,
    source=None,
):
    mongo = MongoDBBase()
    now = int(time.time())
    if expect_output_timestamp is None:
        expect_output_timestamp = now

    outputmessage = {
        "expect_output_timestamp": expect_output_timestamp,
        "handled_timestamp": expect_output_timestamp,
        "status": status,
        "from_user": from_user,
        "platform": platform,
        "chatroom_name": chatroom_name,
        "to_user": to_user,
        "message_type": message_type,
        "message": message,
        "metadata": {} if metadata is None else metadata,
    }
    if source is not None:
        outputmessage["source"] = source

    mid = mongo.insert_one("outputmessages", outputmessage)

    if mid is not None:
        outputmessage["_id"] = ObjectId(mid)
        if should_log_message_content():
            logger.info(f"写入输出消息: {format_std_message_for_log(outputmessage)}")
        return outputmessage
    else:
        return None
