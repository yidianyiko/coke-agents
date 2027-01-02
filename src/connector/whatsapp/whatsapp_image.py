# -*- coding: utf-8 -*-
"""WhatsApp 图片 → 文字描述。

WhatsApp 的媒体是端到端加密的：webhook 里的 imageMessage 只有密文引用，
没有可直接 GET 的 URL（所以 `_extract_message_content` 对图片返回的
media_url 是 None）。要明文得回 Evolution 的
`POST /chat/getBase64FromMediaMessage/{instance}` 换 base64。

`ark_image2text` 认 `data:image/...;base64,` 形式的 URL
（framework/tool/image2text/ark.py:20-22），所以这条路不需要先过 OSS——
比微信那条路少一跳。
"""

import asyncio
from typing import Any, Callable, Dict, Optional, Tuple

from connector.channel.types import StandardMessage
from util.log_util import get_logger

logger = get_logger(__name__)

VISION_PROMPT = "请详细描述图中有什么？输出不要分段和换行."

VISION_FAILED_TEXT = "[图片识别失败]"


class EvolutionImageDescriber:
    """把一条 WhatsApp 图片消息变成一句可读的描述。"""

    def __init__(
        self,
        adapter,
        vision: Optional[Callable[..., str]] = None,
    ):
        self.adapter = adapter
        self._vision = vision

    async def describe(self, std_msg: StandardMessage) -> Tuple[str, Dict[str, Any]]:
        """Returns: (落进 message 字段的文本, 要并进 metadata 的补充字段)。"""
        try:
            base64_data, mimetype = await self.adapter.get_media_base64(
                std_msg.message_id
            )
        except Exception as exc:
            logger.error(f"WhatsApp 图片取件失败: {type(exc).__name__}: {exc}")
            return VISION_FAILED_TEXT, {"media_model_error": "图片下载失败"}

        if not base64_data:
            logger.error(f"WhatsApp 图片取件返回空: {std_msg.message_id}")
            return VISION_FAILED_TEXT, {"media_model_error": "图片下载失败"}

        data_uri = f"data:{mimetype or 'image/jpeg'};base64,{base64_data}"

        try:
            description = await asyncio.to_thread(self._describe_with_vision, data_uri)
            if not description:
                raise ValueError("empty vision response")
        except Exception as exc:
            logger.error(f"WhatsApp 图片识别失败: {type(exc).__name__}: {exc}")
            return VISION_FAILED_TEXT, {"media_model_error": "图片识别失败"}

        caption = (std_msg.content or "").strip()
        if caption and caption != "[图片]":
            return f"{caption}\n[图片内容] {description}", {}
        return description, {}

    def _describe_with_vision(self, data_uri: str) -> str:
        vision = self._vision
        if vision is None:
            from framework.tool.image2text.ark import ark_image2text

            vision = ark_image2text
        return vision(VISION_PROMPT, image_url=data_uri)
