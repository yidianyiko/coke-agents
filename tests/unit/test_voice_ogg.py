# -*- coding: utf-8 -*-
"""语音出口：同一份 PCM，微信要 silk，WhatsApp 要 ogg/opus。

MiniMax 返回的是 24kHz 裸 PCM（framework/tool/text2voice/minimax.py:24-26）。
微信那条路把它编成 silk（`pcm_to_silk`），WhatsApp 收不了 silk——它要
ogg/opus，走 Evolution 的 `sendWhatsAppAudio`。

之前这一版是「语音降级成文本」：能用，但用户发语音得到文字回复，
体验是断的。
"""

import shutil
import subprocess

import pytest

pytestmark = pytest.mark.unit

_HAS_FFMPEG = shutil.which("ffmpeg") is not None
needs_ffmpeg = pytest.mark.skipif(not _HAS_FFMPEG, reason="需要 ffmpeg")


def _silence_pcm(path, seconds=1, rate=24000):
    """1 秒静音的 s16le 单声道 PCM——和 MiniMax 出的形状一致。"""
    path.write_bytes(b"\x00\x00" * rate * seconds)
    return str(path)


class TestPcmToOgg:
    @needs_ffmpeg
    def test_produces_a_real_opus_file(self, tmp_path):
        from util.file_util import pcm_to_ogg

        out = pcm_to_ogg(_silence_pcm(tmp_path / "a.pcm"))

        assert out.endswith(".ogg")
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_name",
                "-of",
                "default=nw=1:nk=1",
                out,
            ],
            capture_output=True,
            text=True,
        )
        assert probe.stdout.strip() == "opus", f"编出来的不是 opus: {probe.stdout!r}"

    @needs_ffmpeg
    def test_duration_survives_the_transcode(self, tmp_path):
        from util.file_util import pcm_to_ogg

        out = pcm_to_ogg(_silence_pcm(tmp_path / "a.pcm", seconds=2))
        probe = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nw=1:nk=1",
                out,
            ],
            capture_output=True,
            text=True,
        )
        assert 1.7 < float(probe.stdout.strip()) < 2.3

    def test_missing_ffmpeg_raises_a_readable_error(self, tmp_path, monkeypatch):
        import util.file_util as fu

        monkeypatch.setattr(fu.shutil, "which", lambda _n: None)
        with pytest.raises(RuntimeError, match="ffmpeg"):
            fu.pcm_to_ogg(_silence_pcm(tmp_path / "a.pcm"))


class TestFormatDispatch:
    def test_wechat_gets_silk(self):
        from agent.tools.voice import audio_format_for_platform

        assert audio_format_for_platform("wechat") == "silk"

    def test_whatsapp_gets_ogg(self):
        from agent.tools.voice import audio_format_for_platform

        assert audio_format_for_platform("whatsapp") == "ogg"

    def test_unknown_platform_falls_back_to_silk(self):
        from agent.tools.voice import audio_format_for_platform

        assert audio_format_for_platform("mastodon") == "silk"
        assert audio_format_for_platform("") == "silk"


class TestWhatsappOutputSendsAudio:
    @pytest.mark.asyncio
    async def test_voice_goes_out_as_audio_not_text(self):
        from tests.unit.connector.whatsapp.test_whatsapp_output import (
            FakeMongo,
            FakeUserDAO,
            _msg,
        )
        from connector.whatsapp.whatsapp_output import WhatsAppOutputWorker

        class Adapter:
            def __init__(self):
                self.audio = []
                self.text = []

            async def send_audio(self, to_user, audio_url, delay=1000):
                self.audio.append((to_user, audio_url))
                return True

            async def send_text(self, to_user, text, delay=1000):
                self.text.append((to_user, text))
                return True

        adapter = Adapter()
        msg = _msg(
            message_type="voice",
            message="我在呀",
            metadata={"url": "https://oss.example.com/a.ogg", "voice_length": 2000},
        )
        await WhatsAppOutputWorker(
            adapter=adapter,
            mongo=FakeMongo([msg]),
            user_dao=FakeUserDAO(),
            save=lambda m: None,
        ).handle_once()

        assert adapter.audio == [("8613800138000", "https://oss.example.com/a.ogg")]
        assert adapter.text == []

    @pytest.mark.asyncio
    async def test_voice_without_a_url_still_degrades_to_text(self):
        from tests.unit.connector.whatsapp.test_whatsapp_output import (
            FakeMongo,
            FakeUserDAO,
            _msg,
        )
        from connector.whatsapp.whatsapp_output import WhatsAppOutputWorker

        class Adapter:
            def __init__(self):
                self.audio = []
                self.text = []

            async def send_audio(self, to_user, audio_url, delay=1000):
                self.audio.append((to_user, audio_url))
                return True

            async def send_text(self, to_user, text, delay=1000):
                self.text.append((to_user, text))
                return True

        adapter = Adapter()
        saved = []
        msg = _msg(message_type="voice", message="我在呀", metadata={})
        await WhatsAppOutputWorker(
            adapter=adapter,
            mongo=FakeMongo([msg]),
            user_dao=FakeUserDAO(),
            save=saved.append,
        ).handle_once()

        assert adapter.text == [("8613800138000", "我在呀")]
        assert saved[0]["status"] == "handled"
