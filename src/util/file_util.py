import sys

import pysilk

sys.path.append(".")

import shutil
import subprocess
import traceback

from util.log_util import get_logger

logger = get_logger(__name__)


def pcm_to_silk(file_path, bit_rate=128000, sample_rate=24000):
    new_file_path = file_path.replace(".pcm", ".silk")

    with open(new_file_path, "wb") as new_f:
        with open(file_path, "rb") as f:
            pysilk.encode(f, new_f, sample_rate=sample_rate, bit_rate=bit_rate)

    return new_file_path


def pcm_to_ogg(file_path, sample_rate=24000, bitrate="32k"):
    """裸 PCM → ogg/opus。WhatsApp 的语音消息只认这个。

    MiniMax 返回的是 24kHz s16le 单声道裸 PCM
    （framework/tool/text2voice/minimax.py:24-26），所以要显式告诉 ffmpeg
    输入的采样格式——ogg 容器没有头部能让它自己猜。

    opus 32kbps 单声道对人声足够，而且这是 WhatsApp 语音条本身的量级。
    """
    if shutil.which("ffmpeg") is None:
        raise RuntimeError(
            "ffmpeg 未安装，无法生成 WhatsApp 语音（apt install ffmpeg）"
        )

    new_file_path = file_path.rsplit(".", 1)[0] + ".ogg"
    result = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-f",
            "s16le",
            "-ar",
            str(sample_rate),
            "-ac",
            "1",
            "-i",
            file_path,
            "-c:a",
            "libopus",
            "-b:a",
            bitrate,
            new_file_path,
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg 转 ogg 失败: {result.stderr.strip()[:300]}")
    return new_file_path


if __name__ == "__main__":
    try:
        path = pcm_to_silk("framework/tool/text2voice/test.pcm")
        print("转换成功！")
    except Exception:
        logger.error(traceback.format_exc())
