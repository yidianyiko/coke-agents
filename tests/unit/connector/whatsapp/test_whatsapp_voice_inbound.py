# -*- coding: utf-8 -*-
"""语音入口：WhatsApp 的 ogg/opus → 文字。

和图片同一条路：媒体是端到端加密的，webhook 里只有密文引用，得回
Evolution 换 base64。区别在解码——

`model_asr._prepare_wav` 的逻辑是「不是 .wav 就当 silk 解」
（framework/tool/voice2text/model_asr.py:115-119）。喂个 ogg 进去，
pilk 会在一堆 opus 字节上失败，报出来的是个跟 opus 毫无关系的 silk 错误。

所以先按后缀分流：silk/amr 走 pilk，ogg/opus/mp3/m4a 走 ffmpeg。
"""

import shutil

import pytest

from connector.channel.types import ChatType, MessageType, StandardMessage

pytestmark = pytest.mark.unit

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 ffmpeg")


class FakeAdapter:
    def __init__(self, result=("T2dnUw==", "audio/ogg; codecs=opus")):
        self.result = result
        self.calls = []

    async def get_media_base64(self, message_id):
        self.calls.append(message_id)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _voice_msg(**overrides):
    base = dict(
        message_id="WAVOICE1",
        platform="whatsapp",
        chat_type=ChatType.PRIVATE,
        from_user="8615201780593@s.whatsapp.net",
        message_type=MessageType.VOICE,
        content="[语音]",
        timestamp=1787624784,
        metadata={},
    )
    base.update(overrides)
    return StandardMessage(**base)


class TestAsrFormatRouting:
    @needs_ffmpeg
    def test_ogg_is_decoded_by_ffmpeg_not_pilk(self, tmp_path):
        """真造一个 ogg/opus 走一遍——用 pilk 解它必然失败。"""
        import subprocess

        from framework.tool.voice2text.model_asr import _prepare_wav

        pcm = tmp_path / "a.pcm"
        pcm.write_bytes(b"\x00\x00" * 24000)
        ogg = str(tmp_path / "a.ogg")
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "s16le",
                "-ar",
                "24000",
                "-ac",
                "1",
                "-i",
                str(pcm),
                "-c:a",
                "libopus",
                ogg,
            ],
            check=True,
        )

        wav = _prepare_wav(ogg)
        assert wav.endswith(".wav")
        assert open(wav, "rb").read(4) == b"RIFF", "没解成真 wav"

    def test_wav_still_passes_through(self, tmp_path):
        from framework.tool.voice2text.model_asr import _prepare_wav

        p = tmp_path / "a.wav"
        p.write_bytes(b"RIFF")
        assert _prepare_wav(str(p)) == str(p)

    def test_silk_still_goes_to_pilk(self, monkeypatch, tmp_path):
        import framework.tool.voice2text.model_asr as asr

        seen = []
        monkeypatch.setattr(asr, "silk_to_wav", lambda p: seen.append(p) or "x.wav")
        p = str(tmp_path / "a.silk")
        assert asr._prepare_wav(p) == "x.wav"
        assert seen == [p]

    def test_unknown_suffix_still_goes_to_pilk(self, monkeypatch, tmp_path):
        import framework.tool.voice2text.model_asr as asr

        monkeypatch.setattr(asr, "silk_to_wav", lambda p: "x.wav")
        assert asr._prepare_wav(str(tmp_path / "a.amr")) == "x.wav"


class TestVoiceTranscriber:
    @pytest.mark.asyncio
    async def test_transcription_replaces_the_placeholder(self):
        from connector.whatsapp.whatsapp_voice import EvolutionVoiceTranscriber

        t = EvolutionVoiceTranscriber(
            FakeAdapter(), transcribe=lambda path: "明天下午三点提醒我开会"
        )
        text, extra = await t.describe(_voice_msg())

        assert text == "明天下午三点提醒我开会"
        assert "media_model_error" not in extra

    @pytest.mark.asyncio
    async def test_asr_failure_degrades_like_the_wechat_path(self):
        from connector.whatsapp.whatsapp_voice import EvolutionVoiceTranscriber

        def boom(path):
            raise RuntimeError("asr down")

        t = EvolutionVoiceTranscriber(FakeAdapter(), transcribe=boom)
        text, extra = await t.describe(_voice_msg())

        assert text == "[语音识别失败]"
        assert extra["media_model_error"]

    @pytest.mark.asyncio
    async def test_empty_transcription_is_a_failure_not_an_empty_message(self):
        from connector.whatsapp.whatsapp_voice import EvolutionVoiceTranscriber

        t = EvolutionVoiceTranscriber(FakeAdapter(), transcribe=lambda p: "  ")
        text, extra = await t.describe(_voice_msg())

        assert text == "[语音识别失败]"
        assert extra["media_model_error"]

    @pytest.mark.asyncio
    async def test_media_fetch_failure_degrades(self):
        from connector.whatsapp.whatsapp_voice import EvolutionVoiceTranscriber

        t = EvolutionVoiceTranscriber(
            FakeAdapter(result=RuntimeError("404")),
            transcribe=lambda p: "不该被调用",
        )
        text, extra = await t.describe(_voice_msg())
        assert text == "[语音识别失败]"

    @pytest.mark.asyncio
    async def test_temp_file_is_cleaned_up(self, tmp_path):
        from pathlib import Path

        from connector.whatsapp.whatsapp_voice import EvolutionVoiceTranscriber

        seen = {}

        def capture(path):
            seen["path"] = path
            return "好"

        t = EvolutionVoiceTranscriber(FakeAdapter(), transcribe=capture)
        await t.describe(_voice_msg())

        assert not Path(seen["path"]).exists(), "临时音频没清掉，会把磁盘堆满"

    @pytest.mark.asyncio
    async def test_asr_runs_off_the_event_loop(self):
        """ASR 是同步 HTTP 调用，几秒起步。跑在 loop 上会把 webhook 和
        出口 worker 一起冻住——和图片那条路同一个坑。"""
        import asyncio

        from connector.whatsapp.whatsapp_voice import EvolutionVoiceTranscriber

        ticks = []

        async def _heartbeat():
            for _ in range(20):
                await asyncio.sleep(0.005)
                ticks.append(1)

        def slow(path):
            import time as _t

            _t.sleep(0.15)
            return "好"

        t = EvolutionVoiceTranscriber(FakeAdapter(), transcribe=slow)
        beat = asyncio.create_task(_heartbeat())
        await asyncio.sleep(0)
        await t.describe(_voice_msg())
        during = len(ticks)
        beat.cancel()

        assert during >= 10, f"事件循环被阻塞，只跳了 {during} 次"


class TestIngestorAcceptsVoice:
    @pytest.mark.asyncio
    async def test_voice_is_no_longer_dropped(self):
        from connector.whatsapp.whatsapp_input import WhatsAppIngestor
        from tests.unit.connector.whatsapp.test_whatsapp_input import (
            FakeMongo,
            FakeUserDAO,
        )

        class T:
            async def describe(self, std_msg):
                return "明天提醒我开会", {}

        mongo = FakeMongo()
        await WhatsAppIngestor(
            user_dao=FakeUserDAO(),
            mongo=mongo,
            publish=lambda e: None,
            character_alias="coke",
            voice_transcriber=T(),
        ).ingest(_voice_msg())

        doc = mongo.inserted[0][1]
        assert doc["message"] == "明天提醒我开会"
        assert doc["message_type"] == "voice"

    @pytest.mark.asyncio
    async def test_voice_without_transcriber_is_dropped(self):
        from connector.whatsapp.whatsapp_input import WhatsAppIngestor
        from tests.unit.connector.whatsapp.test_whatsapp_input import (
            FakeMongo,
            FakeUserDAO,
        )

        mongo = FakeMongo()
        result = await WhatsAppIngestor(
            user_dao=FakeUserDAO(),
            mongo=mongo,
            publish=lambda e: None,
            character_alias="coke",
            voice_transcriber=None,
        ).ingest(_voice_msg())

        assert result is None
        assert mongo.inserted == []
