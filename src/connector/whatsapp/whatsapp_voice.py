# -*- coding: utf-8 -*-
"""WhatsApp 语音 → 文字。

和图片同一条路（`whatsapp_image.py`）：媒体端到端加密，webhook 里只有密文
引用，得回 Evolution 换 base64。

区别在这一步落地成文件再走 ASR——SenseVoice 那一端只吃文件路径
（`framework/tool/voice2text/model_asr.voice_to_text`），而且它内部会按后缀
决定用 pilk 还是 ffmpeg 解码，所以**后缀必须写对**。
"""

import asyncio
import os
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from connector.channel.types import StandardMessage
from util.log_util import get_logger

logger = get_logger(__name__)

ASR_FAILED_TEXT = "[语音识别失败]"

_MIME_SUFFIXES = {
    "audio/ogg": ".ogg",
    "audio/opus": ".ogg",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
}


def suffix_for_mimetype(mimetype: Optional[str]) -> str:
    """WhatsApp 的语音条是 ogg/opus，mimetype 常带 codecs 参数
    （`audio/ogg; codecs=opus`），所以先切掉分号后面那截。"""
    base = (mimetype or "").split(";", 1)[0].strip().lower()
    return _MIME_SUFFIXES.get(base, ".ogg")


class EvolutionVoiceTranscriber:
    """把一条 WhatsApp 语音消息变成文字。

    接口和 `EvolutionImageDescriber` 一样是 `describe()`，这样入口那边
    两种媒体走同一个形状。
    """

    def __init__(self, adapter, transcribe: Optional[Callable[[str], str]] = None):
        self.adapter = adapter
        self._transcribe = transcribe

    async def describe(self, std_msg: StandardMessage) -> Tuple[str, Dict[str, Any]]:
        """Returns: (落进 message 字段的文本, 要并进 metadata 的补充字段)。"""
        try:
            base64_data, mimetype = await self.adapter.get_media_base64(
                std_msg.message_id
            )
        except Exception as exc:
            logger.error(f"WhatsApp 语音取件失败: {type(exc).__name__}: {exc}")
            return ASR_FAILED_TEXT, {"media_model_error": "语音下载失败"}

        if not base64_data:
            logger.error(f"WhatsApp 语音取件返回空: {std_msg.message_id}")
            return ASR_FAILED_TEXT, {"media_model_error": "语音下载失败"}

        import base64

        path = None
        try:
            suffix = suffix_for_mimetype(mimetype)
            fd, path = tempfile.mkstemp(suffix=suffix, prefix="wa-voice-")
            with os.fdopen(fd, "wb") as f:
                f.write(base64.b64decode(base64_data))

            text = await asyncio.to_thread(self._run_transcribe, path)
            if not (text or "").strip():
                raise ValueError("empty transcription")
            return text.strip(), {}
        except Exception as exc:
            logger.error(f"WhatsApp 语音识别失败: {type(exc).__name__}: {exc}")
            return ASR_FAILED_TEXT, {"media_model_error": "语音识别失败"}
        finally:
            if path:
                try:
                    Path(path).unlink(missing_ok=True)
                except Exception as exc:
                    logger.warning(f"语音临时文件清理失败: {exc}")

    def _run_transcribe(self, path: str) -> str:
        transcribe = self._transcribe
        if transcribe is None:
            from framework.tool.voice2text.model_asr import voice_to_text

            transcribe = voice_to_text
        return transcribe(path) or ""
