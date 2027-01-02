# -*- coding: utf-8 -*-
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.append(".")

import xml.etree.ElementTree as ET

from connector.ecloud.ecloud_api import EcloudApi
from util.log_util import get_logger

logger = get_logger(__name__)


def is_group_message(data: dict) -> bool:
    """判断是否为群消息

    群消息类型以 '8' 开头：80001, 80002, 80004, 80014
    私聊消息类型以 '6' 开头：60001, 60002, 60004, 60014
    """
    return data.get("messageType", "").startswith("8")


def is_mention_bot(
    content: str, bot_wxid: str, bot_nickname: str, atlist: list = None
) -> bool:
    """检测消息是否@了机器人

    E云@消息格式: @昵称 消息内容
    优先检查 atlist 字段（更可靠），其次检查消息内容

    Args:
        content: 消息内容
        bot_wxid: 机器人的微信ID
        bot_nickname: 机器人的昵称
        atlist: E云提供的@列表，包含被@的wxid

    Returns:
        bool: 是否@了机器人
    """
    if atlist and bot_wxid in atlist:
        return True

    if not content:
        return False
    mention_pattern = f"@{bot_nickname}"
    return mention_pattern in content


def should_respond_to_group_message(
    data: dict, config: dict, bot_wxid: str, bot_nickname: str
) -> bool:
    """判断是否应该响应群消息

    Args:
        data: E云消息数据
        config: group_chat 配置
        bot_wxid: 机器人的微信ID
        bot_nickname: 机器人的昵称

    Returns:
        bool: 是否应该响应
    """
    if not config.get("enabled", False):
        return False

    group_id = data["data"].get("fromGroup")
    if not group_id:
        return False

    whitelist = config.get("whitelist_groups", [])
    reply_mode = config.get("reply_mode", {})

    if group_id in whitelist:
        return reply_mode.get("whitelist") == "all"
    else:
        if reply_mode.get("others") == "mention_only":
            content = data["data"].get("content", "")
            atlist = data["data"].get("atlist", [])
            return is_mention_bot(content, bot_wxid, bot_nickname, atlist)
        return False





def ecloud_message_to_std(message):
    """将 E云消息转换为标准格式

    支持私聊消息类型：60001(文本), 60002(图片), 60004(语音), 60014(引用)
    支持群聊消息类型：80001(文本), 80002(图片), 80004(语音), 80014(引用)
    """
    msg_type = message["messageType"]

    is_group = is_group_message(message)
    group_id = message["data"].get("fromGroup") if is_group else None

    type_mapping = {
        "60001": ecloud_message_to_std_text_single,
        "80001": ecloud_message_to_std_text_single,
        "60002": ecloud_message_to_std_image_single,
        "80002": ecloud_message_to_std_image_single,
        "60004": ecloud_message_to_std_voice_single,
        "80004": ecloud_message_to_std_voice_single,
        "60014": ecloud_message_to_std_reference_single,
        "80014": ecloud_message_to_std_reference_single,
    }

    handler = type_mapping.get(msg_type)
    if handler:
        std_msg = handler(message)
        std_msg["chatroom_name"] = group_id
        new_msg_id = message["data"].get("newMsgId")
        if new_msg_id:
            std_msg["metadata"]["new_msg_id"] = str(new_msg_id)
        if is_group:
            std_msg["metadata"]["original_sender_wxid"] = message["data"].get(
                "fromUser"
            )
        return std_msg
    return None


def ecloud_message_to_std_text_single(message):
    return {
        "input_timestamp": message["data"]["timestamp"],
        "handled_timestamp": None,
        "status": "pending",
        "platform": "wechat",
        "chatroom_name": None,
        "message_type": "text",
        "message": message["data"]["content"],
        "metadata": {},
    }


def ecloud_message_to_std_reference_single(message):
    metadata = {"reference": {"user": "未知", "text": ""}}
    content_xml = ET.fromstring(message["data"]["content"])

    user_nodes = content_xml.findall(".//displayname")
    for user_node in user_nodes:
        if user_node.text is not None:
            metadata["reference"]["user"] = user_node.text
    text_nodes = content_xml.findall(".//content")
    for text_node in text_nodes:
        if text_node.text is not None:
            metadata["reference"]["text"] = text_node.text

    return {
        "input_timestamp": message["data"]["timestamp"],
        "handled_timestamp": None,
        "status": "pending",
        "platform": "wechat",
        "chatroom_name": None,
        "message_type": "reference",
        "message": message["data"]["title"],
        "metadata": metadata,
    }


def ecloud_message_to_std_voice_single(message):
    resp_json = EcloudApi.get_message_voice(
        {
            "wId": message["data"]["wId"],
            "msgId": message["data"]["msgId"],
            "fromUser": message["data"]["fromUser"],
            "bufId": message["data"]["bufId"],
            "length": message["data"]["length"],
        }
    )
    voice_url = _extract_media_url(resp_json, media_label="语音")
    if not voice_url:
        return _media_fallback_message(message, "voice", "[语音]", resp_json)

    from framework.tool.voice2text.model_asr import voice_to_text

    file_path = None
    voice_text = None
    media_error = None
    try:
        file_path = _download_temp_media(voice_url, suffix=".silk")
        voice_text = voice_to_text(file_path)
        if not voice_text:
            media_error = "语音识别失败"
    except Exception as exc:
        logger.error("Voice ingestion failed: %s", type(exc).__name__)
        media_error = "语音下载或识别失败"
    finally:
        if file_path:
            try:
                Path(file_path).unlink(missing_ok=True)
            except Exception as exc:
                logger.warning("Voice temp cleanup failed: %s", type(exc).__name__)

    metadata = {"voice_length": message["data"]["voiceLength"]}
    if media_error:
        metadata["media_model_error"] = media_error

    return {
        "input_timestamp": message["data"]["timestamp"],
        "handled_timestamp": None,
        "status": "pending",
        "platform": "wechat",
        "chatroom_name": None,
        "message_type": "voice",
        "message": voice_text or "（她发来一条语音，系统没能转写出内容）",
        "metadata": metadata,
    }


def ecloud_message_to_std_image_single(message):
    resp_json = EcloudApi.get_message_image(
        {
            "wId": message["data"]["wId"],
            "msgId": message["data"]["msgId"],
            "content": message["data"]["content"],
        }
    )
    image_url = _extract_media_url(resp_json, media_label="图片")
    if not image_url:
        return _media_fallback_message(message, "image", "[图片]", resp_json)

    from framework.tool.image2text.ark import ark_image2text
    metadata = {"url": image_url}
    try:
        image_text = ark_image2text(
            "请详细描述图中有什么？输出不要分段和换行.", image_url
        )
        if not image_text:
            raise ValueError("empty vision response")
    except Exception as exc:
        logger.error("Image understanding failed: %s", type(exc).__name__)
        image_text = "[图片识别失败]"
        metadata["media_model_error"] = "图片识别失败"

    m = {
        "input_timestamp": message["data"]["timestamp"],
        "handled_timestamp": None,
        "status": "pending",
        "platform": "wechat",
        "chatroom_name": None,
        "message_type": "image",
        "message": image_text,
        "metadata": metadata,
    }
    return m


def _download_temp_media(url: str, suffix: str) -> str:
    """Download one temporary inbound media file with a bounded size."""
    import requests

    timeout = float(os.getenv("COKE_MEDIA_DOWNLOAD_TIMEOUT_S") or "15")
    max_bytes = int(os.getenv("COKE_MEDIA_DOWNLOAD_MAX_BYTES") or 25 * 1024 * 1024)
    response = requests.get(
        url,
        stream=True,
        timeout=timeout,
        headers={"User-Agent": "coke-media/1.0"},
    )
    try:
        response.raise_for_status()
        temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=suffix)
        path = temp_file.name
        written = 0
        try:
            with temp_file:
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > max_bytes:
                        raise ValueError("media exceeds configured size limit")
                    temp_file.write(chunk)
            if written == 0:
                raise ValueError("media download returned empty content")
            return path
        except Exception:
            Path(path).unlink(missing_ok=True)
            raise
    finally:
        response.close()


def _extract_media_url(resp_json, media_label: str):
    if not resp_json:
        logger.warning("%s media fetch returned empty response", media_label)
        return None

    data = resp_json.get("data")
    if resp_json.get("code") != "1000" or not isinstance(data, dict):
        logger.warning(
            "%s media fetch failed: code=%s message=%s",
            media_label,
            resp_json.get("code"),
            resp_json.get("message", "unknown error"),
        )
        return None

    url = data.get("url")
    if not url:
        logger.warning("%s media fetch response missing url", media_label)
        return None
    return url


def _media_fallback_message(message, message_type: str, placeholder: str, resp_json):
    error_message = "media fetch failed"
    if resp_json:
        error_message = resp_json.get("message") or error_message

    return {
        "input_timestamp": message["data"]["timestamp"],
        "handled_timestamp": None,
        "status": "pending",
        "platform": "wechat",
        "chatroom_name": None,
        "message_type": message_type,
        "message": placeholder,
        "metadata": {
            "media_fetch_error": error_message,
        },
    }


def std_to_ecloud_message(message):
    if message["message_type"] in ["text"]:
        return std_to_ecloud_message_text(message)
    if message["message_type"] in ["voice"]:
        return std_to_ecloud_message_voice(message)
    if message["message_type"] in ["image"]:
        return std_to_ecloud_message_image(message)


def std_to_ecloud_message_text(message):
    return {"content": message["message"]}


def std_to_ecloud_message_voice(message):
    return {
        "content": message["metadata"]["url"],
        "length": message["metadata"]["voice_length"],
    }


def std_to_ecloud_message_image(message):
    return {"content": message["metadata"]["url"]}
