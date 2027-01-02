# -*- coding: utf-8 -*-
"""WhatsApp 出口：outputmessages → Evolution API。

这条路在改动前**根本不存在**——ecloud_output.py:41 写死了
`{"platform": "wechat"}`，agent 打好标的 whatsapp 回复会永远 pending
躺在库里。这些测试就是那条缺失的路的钉子。
"""

import pytest

from connector.whatsapp.whatsapp_output import WhatsAppOutputWorker

pytestmark = pytest.mark.unit

USER = {
    "_id": "u1",
    "platforms": {"whatsapp": {"id": "8613800138000@s.whatsapp.net"}},
}
CHARACTER = {"_id": "c1", "name": "coke", "platforms": {"whatsapp": {"id": "861390"}}}


class FakeAdapter:
    def __init__(self, ok=True):
        self.ok = ok
        self.sent_text = []
        self.sent_media = []

    async def send_text(self, to_user, text, delay=1000):
        self.sent_text.append((to_user, text))
        return self.ok

    async def send_media(self, to_user, media_type, caption, media_url, delay=1000):
        self.sent_media.append((to_user, media_type, caption, media_url))
        return self.ok


class FakeMongo:
    def __init__(self, pending=None):
        self.pending = list(pending or [])
        self.queries = []

    def find_one(self, collection, query):
        self.queries.append((collection, query))
        return self.pending.pop(0) if self.pending else None


class FakeUserDAO:
    def __init__(self, by_id=None):
        self._by_id = {"u1": USER, "c1": CHARACTER} if by_id is None else by_id

    def get_user_by_id(self, uid):
        return self._by_id.get(uid)


def _msg(**overrides):
    base = {
        "_id": "o1",
        "platform": "whatsapp",
        "status": "pending",
        "from_user": "c1",
        "to_user": "u1",
        "chatroom_name": None,
        "message_type": "text",
        "message": "我在",
        "metadata": {},
        "expect_output_timestamp": 1755800000,
    }
    base.update(overrides)
    return base


def _worker(mongo, adapter, saved=None, dao=None):
    return WhatsAppOutputWorker(
        adapter=adapter,
        mongo=mongo,
        user_dao=dao or FakeUserDAO(),
        save=(saved.append if saved is not None else lambda m: None),
    )


class TestOutputHandler:
    @pytest.mark.asyncio
    async def test_only_claims_whatsapp_messages(self):
        mongo = FakeMongo()
        await _worker(mongo, FakeAdapter()).handle_once()

        _, query = mongo.queries[0]
        assert query["platform"] == "whatsapp"
        assert query["status"] == "pending"

    @pytest.mark.asyncio
    async def test_no_pending_message_is_a_quiet_noop(self):
        saved = []
        adapter = FakeAdapter()
        await _worker(FakeMongo(), adapter, saved).handle_once()

        assert adapter.sent_text == []
        assert saved == []

    @pytest.mark.asyncio
    async def test_text_is_sent_to_the_users_number(self):
        adapter = FakeAdapter()
        await _worker(FakeMongo([_msg()]), adapter).handle_once()

        assert adapter.sent_text == [("8613800138000", "我在")]

    @pytest.mark.asyncio
    async def test_sent_message_is_marked_handled(self):
        saved = []
        await _worker(FakeMongo([_msg()]), FakeAdapter(), saved).handle_once()

        assert saved[0]["status"] == "handled"
        assert saved[0]["handled_timestamp"] is not None

    @pytest.mark.asyncio
    async def test_send_failure_marks_failed_not_handled(self):
        saved = []
        await _worker(FakeMongo([_msg()]), FakeAdapter(ok=False), saved).handle_once()

        assert saved[0]["status"] == "failed"

    @pytest.mark.asyncio
    async def test_unresolvable_user_marks_failed(self):
        saved = []
        worker = _worker(
            FakeMongo([_msg()]), FakeAdapter(), saved, dao=FakeUserDAO(by_id={})
        )
        await worker.handle_once()

        assert saved[0]["status"] == "failed"

    @pytest.mark.asyncio
    async def test_image_goes_out_as_media_with_caption(self):
        adapter = FakeAdapter()
        msg = _msg(
            message_type="image",
            message="给你看",
            metadata={"url": "https://oss.example.com/a.png"},
        )
        await _worker(FakeMongo([msg]), adapter).handle_once()

        assert adapter.sent_media == [
            ("8613800138000", "image", "给你看", "https://oss.example.com/a.png")
        ]

    @pytest.mark.asyncio
    async def test_group_reply_targets_the_chatroom(self):
        adapter = FakeAdapter()
        msg = _msg(chatroom_name="120363000000000000@g.us")
        await _worker(FakeMongo([msg]), adapter).handle_once()

        assert adapter.sent_text[0][0] == "120363000000000000@g.us"

    @pytest.mark.asyncio
    async def test_voice_without_url_degrades_to_text(self):
        adapter = FakeAdapter()
        saved = []
        msg = _msg(message_type="voice", message="我在呀", metadata={})
        await _worker(FakeMongo([msg]), adapter, saved).handle_once()

        assert adapter.sent_text == [("8613800138000", "我在呀")]
        assert saved[0]["status"] == "handled"


class TestOutputDoesNotBlockTheEventLoop:
    @pytest.mark.asyncio
    async def test_slow_mongo_does_not_freeze_the_loop(self):
        """出口 worker 和 webhook 服务器跑在**同一个事件循环**上
        （whatsapp_channel.run_whatsapp_channel 里 create_task 起的）。

        它每秒轮询一次 outputmessages，用的是同步 pymongo。查询条件
        `{platform, status, expect_output_timestamp}` 上没有复合索引，
        集合一大就是扫描——直接在 loop 上跑，每秒冻一次，webhook 会开始丢消息。
        """
        import asyncio

        ticks = []

        async def _heartbeat():
            for _ in range(20):
                await asyncio.sleep(0.005)
                ticks.append(1)

        class SlowMongo(FakeMongo):
            def find_one(self, collection, query):
                import time as _t

                _t.sleep(0.15)
                return super().find_one(collection, query)

        beat = asyncio.create_task(_heartbeat())
        await asyncio.sleep(0)
        await _worker(SlowMongo([_msg()]), FakeAdapter()).handle_once()
        during = len(ticks)
        beat.cancel()

        assert during >= 10, f"事件循环被阻塞了，handle_once 期间只跳了 {during} 次"
