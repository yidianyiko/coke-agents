from __future__ import annotations

import os
from pathlib import Path

import httpx
import pilk

from util.log_util import get_logger

logger = get_logger(__name__)

DEFAULT_BASE_URL = "https://api.siliconflow.cn/v1"
DEFAULT_ASR_MODEL = "FunAudioLLM/SenseVoiceSmall"
DEFAULT_TIMEOUT_S = 60.0


def voice_to_text(file_path: str) -> str | None:
    api_key = _api_key_from_env()
    if not api_key:
        logger.error(
            "SiliconFlow ASR API key missing: set SILICONFLOW_API_KEY "
            "or SiliconFlow_API_KEY"
        )
        return None

    base_url = (os.getenv("SILICONFLOW_BASE_URL") or DEFAULT_BASE_URL).strip()
    asr_model = (os.getenv("COKE_ASR_MODEL") or DEFAULT_ASR_MODEL).strip()
    timeout_s = _timeout_from_env()
    wav_path: str | None = None
    client = None
    cleanup_paths: list[str] = []

    try:
        wav_path = _prepare_wav(file_path)
        if Path(wav_path) != Path(file_path):
            cleanup_paths.append(wav_path)

        with open(wav_path, "rb") as wav_file:
            wav_bytes = wav_file.read()

        client = httpx.Client(timeout=timeout_s)
        response = client.post(
            f"{base_url.rstrip('/')}/audio/transcriptions",
            headers={"Authorization": f"Bearer {api_key}"},
            data={"model": asr_model},
            files={
                "file": (
                    Path(wav_path).name,
                    wav_bytes,
                    "audio/wav",
                )
            },
            timeout=timeout_s,
        )
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            logger.error("SiliconFlow ASR returned non-object JSON: %r", body)
            return None

        text = str(body.get("text") or "").strip()
        return text or None
    except Exception as exc:
        logger.error("SiliconFlow ASR failed for %s: %s", file_path, exc)
        return None
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        _cleanup_temp_files(cleanup_paths)


def silk_to_wav(file_path: str, sr: int = 16000) -> str:
    wav_path = f"{file_path}.wav"
    pilk.silk_to_wav(file_path, wav_path, rate=sr)
    return wav_path


def _api_key_from_env() -> str:
    return (
        os.getenv("SILICONFLOW_API_KEY") or os.getenv("SiliconFlow_API_KEY") or ""
    ).strip()


def _timeout_from_env() -> float:
    raw_value = os.getenv("COKE_MEDIA_MODEL_TIMEOUT_S")
    if raw_value is None or not raw_value.strip():
        return DEFAULT_TIMEOUT_S
    try:
        timeout_s = float(raw_value)
    except ValueError:
        logger.error(
            "Invalid COKE_MEDIA_MODEL_TIMEOUT_S=%r; using default %s",
            raw_value,
            DEFAULT_TIMEOUT_S,
        )
        return DEFAULT_TIMEOUT_S
    if timeout_s <= 0:
        logger.error(
            "COKE_MEDIA_MODEL_TIMEOUT_S must be positive; using default %s",
            DEFAULT_TIMEOUT_S,
        )
        return DEFAULT_TIMEOUT_S
    return timeout_s


_FFMPEG_SUFFIXES = {".ogg", ".opus", ".oga", ".mp3", ".m4a", ".aac", ".webm"}


def _prepare_wav(file_path: str) -> str:
    """把任意入站音频弄成 wav（SenseVoice 那一端只吃 wav）。

    这里原本是「不是 .wav 就当 silk 解」。微信只发 silk，所以一直没事；
    WhatsApp 发 ogg/opus 进来，pilk 会在一堆 opus 字节上失败，报出来的是个
    跟 opus 毫无关系的 silk 错误——查起来能绕很远。

    未知后缀仍然回落到 pilk：微信那条路的临时文件后缀不总是 .silk，
    保留原来的兜底行为。
    """
    path = Path(file_path)
    suffix = path.suffix.lower()
    if suffix == ".wav":
        return file_path
    if suffix in _FFMPEG_SUFFIXES:
        return audio_to_wav(file_path)
    return silk_to_wav(file_path)


def audio_to_wav(file_path: str) -> str:
    """ffmpeg 转 wav（16kHz 单声道——ASR 用不上更高采样率）。"""
    import shutil
    import subprocess

    if shutil.which("ffmpeg") is None:
        raise RuntimeError(
            "ffmpeg 未安装，无法解码 WhatsApp 语音（apt install ffmpeg）"
        )

    out = file_path.rsplit(".", 1)[0] + ".wav"
    result = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-i",
            file_path,
            "-ar",
            "16000",
            "-ac",
            "1",
            out,
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg 转 wav 失败: {result.stderr.strip()[:300]}")
    return out


def _cleanup_temp_files(paths: list[str]) -> None:
    for path in dict.fromkeys(paths):
        try:
            temp_path = Path(path)
            if temp_path.exists():
                temp_path.unlink()
        except Exception as exc:
            logger.error("Failed to clean temporary ASR file %s: %s", path, exc)
