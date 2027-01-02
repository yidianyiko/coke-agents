# -*- coding: utf-8 -*-
"""WhatsApp 图片入口：加密媒体 → base64 → 视觉描述 → inputmessages.message。

WhatsApp 的图片是端到端加密的，webhook 里只有密文引用，没有可直接访问的
URL（`_extract_message_content` 对 imageMessage 返回的 media_url 就是 None）。
拿明文得回 Evolution 换 base64。

好在 `ark_image2text` 认 data URI（framework/tool/image2text/ark.py:22），
所以这条路**不需要先传 OSS** —— 比微信那条路少一跳。
"""

import pytest

from connector.channel.types import ChatType, MessageType, StandardMessage
from connector.whatsapp.whatsapp_image import EvolutionImageDescriber

pytestmark = pytest.mark.unit


class FakeAdapter:
    def __init__(self, base64_result=("AAAA", "image/jpeg")):
        self.base64_result = base64_result
        self.calls = []

    async def get_media_base64(self, message_id):
        self.calls.append(message_id)
        if isinstance(self.base64_result, Exception):
            raise self.base64_result
        return self.base64_result


def _image_msg(**overrides):
    base = dict(
        message_id="WAIMG1",
        platform="whatsapp",
        chat_type=ChatType.PRIVATE,
        from_user="8613800138000@s.whatsapp.net",
        message_type=MessageType.IMAGE,
        content="[图片]",
        timestamp=1755800000,
        metadata={},
    )
    base.update(overrides)
    return StandardMessage(**base)


class TestEvolutionImageDescriber:
    @pytest.mark.asyncio
    async def test_vision_gets_a_data_uri_not_a_bare_base64(self):
        seen = {}

        def fake_vision(prompt, image_url):
            seen["url"] = image_url
            return "一只橘猫趴在窗台上"

        adapter = FakeAdapter(("QUJD", "image/jpeg"))
        describer = EvolutionImageDescriber(adapter, vision=fake_vision)
        await describer.describe(_image_msg())

        assert seen["url"] == "data:image/jpeg;base64,QUJD"

    @pytest.mark.asyncio
    async def test_description_replaces_the_placeholder_content(self):
        describer = EvolutionImageDescriber(
            FakeAdapter(), vision=lambda p, image_url: "一只橘猫趴在窗台上"
        )
        text, extra = await describer.describe(_image_msg())

        assert text == "一只橘猫趴在窗台上"
        assert "media_model_error" not in extra

    @pytest.mark.asyncio
    async def test_caption_is_kept_alongside_the_description(self):
        describer = EvolutionImageDescriber(
            FakeAdapter(), vision=lambda p, image_url: "一只橘猫"
        )
        text, _ = await describer.describe(_image_msg(content="你看这个"))

        assert "你看这个" in text
        assert "一只橘猫" in text

    @pytest.mark.asyncio
    async def test_vision_failure_degrades_like_the_wechat_path(self):
        def boom(prompt, image_url):
            raise RuntimeError("ark down")

        describer = EvolutionImageDescriber(FakeAdapter(), vision=boom)
        text, extra = await describer.describe(_image_msg())

        assert text == "[图片识别失败]"
        assert extra["media_model_error"]

    @pytest.mark.asyncio
    async def test_media_fetch_failure_degrades_too(self):
        describer = EvolutionImageDescriber(
            FakeAdapter(base64_result=RuntimeError("404")),
            vision=lambda p, image_url: "不该被调用",
        )
        text, extra = await describer.describe(_image_msg())

        assert text == "[图片识别失败]"
        assert extra["media_model_error"]

    @pytest.mark.asyncio
    async def test_empty_base64_does_not_reach_vision(self):
        called = []
        describer = EvolutionImageDescriber(
            FakeAdapter(base64_result=("", "image/jpeg")),
            vision=lambda p, image_url: called.append(1),
        )
        text, extra = await describer.describe(_image_msg())

        assert called == []
        assert text == "[图片识别失败]"
        assert extra["media_model_error"]


class TestIngestorUsesDescriber:
    @pytest.mark.asyncio
    async def test_image_message_is_described_before_it_is_stored(self):
        from connector.whatsapp.whatsapp_input import WhatsAppIngestor
        from tests.unit.connector.whatsapp.test_whatsapp_input import (
            FakeMongo,
            FakeUserDAO,
        )

        class Describer:
            async def describe(self, std_msg):
                return "一只橘猫趴在窗台上", {"vision_model": "fake"}

        mongo = FakeMongo()
        ingestor = WhatsAppIngestor(
            user_dao=FakeUserDAO(),
            mongo=mongo,
            publish=lambda e: None,
            character_alias="coke",
            image_describer=Describer(),
        )
        await ingestor.ingest(_image_msg())

        doc = mongo.inserted[0][1]
        assert doc["message"] == "一只橘猫趴在窗台上"
        assert doc["message_type"] == "image"
        assert doc["metadata"]["vision_model"] == "fake"

    @pytest.mark.asyncio
    async def test_image_without_describer_is_dropped_not_stored_as_placeholder(self):
        from connector.whatsapp.whatsapp_input import WhatsAppIngestor
        from tests.unit.connector.whatsapp.test_whatsapp_input import (
            FakeMongo,
            FakeUserDAO,
        )

        mongo = FakeMongo()
        ingestor = WhatsAppIngestor(
            user_dao=FakeUserDAO(),
            mongo=mongo,
            publish=lambda e: None,
            character_alias="coke",
            image_describer=None,
        )
        result = await ingestor.ingest(_image_msg())

        assert result is None
        assert mongo.inserted == []


class TestVisionDoesNotBlockTheEventLoop:
    @pytest.mark.asyncio
    async def test_blocking_vision_call_runs_off_the_loop(self):
        """视觉模型是同步阻塞调用（ark_image2text 走 requests），而
        describe() 跑在 webhook 的 async 路径上——aiohttp handler →
        handle_webhook → _emit_message → ingest → describe。直接调用会把
        整个事件循环冻住几秒：webhook 收不了新消息，**出口 worker 也发不出
        消息**（同一个 loop）。Evolution 那边还可能因此判 webhook 超时重推。

        钉法：让 vision 在调用期间断言"事件循环还活着"。
        """
        import asyncio

        ticks = []

        async def _heartbeat():
            for _ in range(20):
                await asyncio.sleep(0.005)
                ticks.append(1)

        def slow_blocking_vision(prompt, image_url):
            import time as _t

            _t.sleep(0.15)
            return "一只橘猫"

        describer = EvolutionImageDescriber(FakeAdapter(), vision=slow_blocking_vision)

        beat = asyncio.create_task(_heartbeat())
        await asyncio.sleep(0)
        await describer.describe(_image_msg())
        during = len(ticks)
        beat.cancel()

        assert during >= 10, f"事件循环被阻塞了，describe 期间只跳了 {during} 次"
