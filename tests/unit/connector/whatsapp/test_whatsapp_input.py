# -*- coding: utf-8 -*-
"""WhatsApp 入口：StandardMessage → inputmessages。

对照 ecloud_input.py 的同一条路：解析角色 → 解析/新建用户 → 去重 → 落库 →
发 Redis 事件。这里每一步都用假件顶住，不碰真库。
"""

import pytest

from connector.channel.types import ChatType, MessageType, StandardMessage
from connector.whatsapp.whatsapp_input import WhatsAppIngestor

pytestmark = pytest.mark.unit

CHARACTER = {
    "_id": "c1",
    "name": "coke",
    "platforms": {"whatsapp": {"id": "8613900139000", "nickname": "coke"}},
}


class FakeUserDAO:
    def __init__(self, characters=None, users=None):
        self._characters = characters if characters is not None else [CHARACTER]
        self._users = users if users is not None else []
        self.created = []
        self.updated = []

    def find_characters(self, query=None, limit=0):
        return list(self._characters)

    def find_users(self, query=None, limit=0):
        wanted = (query or {}).get("platforms.whatsapp.id")
        return [
            u
            for u in self._users
            if u.get("platforms", {}).get("whatsapp", {}).get("id") == wanted
        ]

    def update_user(self, uid, update):
        self.updated.append((uid, update))
        return True

    def create_user(self, doc):
        self.created.append(doc)
        uid = f"u{len(self.created)}"
        doc["_id"] = uid
        self._users.append(doc)
        return uid


class FakeMongo:
    def __init__(self, existing=None):
        self.existing = existing or []
        self.inserted = []

    def find_one(self, collection, query):
        for doc in self.existing:
            if doc.get("metadata", {}).get("new_msg_id") == query.get(
                "metadata.new_msg_id"
            ):
                return doc
        return None

    def insert_one(self, collection, doc):
        self.inserted.append((collection, doc))
        return f"m{len(self.inserted)}"


def _std(**overrides) -> StandardMessage:
    base = dict(
        message_id="WAMSG1",
        platform="whatsapp",
        chat_type=ChatType.PRIVATE,
        from_user="8613800138000@s.whatsapp.net",
        to_user="bot",
        message_type=MessageType.TEXT,
        content="在吗",
        timestamp=1755800000,
        metadata={"pushName": "阿伟"},
    )
    base.update(overrides)
    return StandardMessage(**base)


def _ingestor(user_dao=None, mongo=None, published=None):
    return WhatsAppIngestor(
        user_dao=user_dao or FakeUserDAO(),
        mongo=mongo or FakeMongo(),
        publish=(published.append if published is not None else lambda *a, **k: None),
        character_alias="coke",
    )


class TestIngest:
    @pytest.mark.asyncio
    async def test_new_user_is_created_with_whatsapp_platform_id(self):
        dao = FakeUserDAO(users=[])
        mongo = FakeMongo()
        await _ingestor(dao, mongo).ingest(_std())

        assert len(dao.created) == 1
        created = dao.created[0]
        assert created["platforms"]["whatsapp"]["id"] == (
            "8613800138000@s.whatsapp.net"
        )
        assert created["is_character"] is False
        assert created["status"] == "normal"

    @pytest.mark.asyncio
    async def test_new_user_takes_push_name_as_nickname(self):
        dao = FakeUserDAO(users=[])
        await _ingestor(dao).ingest(_std())
        assert dao.created[0]["platforms"]["whatsapp"]["nickname"] == "阿伟"

    @pytest.mark.asyncio
    async def test_existing_user_is_reused_not_duplicated(self):
        dao = FakeUserDAO(
            users=[
                {
                    "_id": "u-existing",
                    "platforms": {"whatsapp": {"id": "8613800138000@s.whatsapp.net"}},
                }
            ]
        )
        mongo = FakeMongo()
        await _ingestor(dao, mongo).ingest(_std())

        assert dao.created == []
        assert mongo.inserted[0][1]["from_user"] == "u-existing"

    @pytest.mark.asyncio
    async def test_message_lands_in_inputmessages_with_character_as_to_user(self):
        mongo = FakeMongo()
        await _ingestor(mongo=mongo).ingest(_std())

        collection, doc = mongo.inserted[0]
        assert collection == "inputmessages"
        assert doc["to_user"] == "c1"
        assert doc["platform"] == "whatsapp"

    @pytest.mark.asyncio
    async def test_duplicate_message_id_is_skipped(self):
        mongo = FakeMongo(existing=[{"metadata": {"new_msg_id": "WAMSG1"}}])
        result = await _ingestor(mongo=mongo).ingest(_std())

        assert result is None
        assert mongo.inserted == []

    @pytest.mark.asyncio
    async def test_stream_event_is_published_after_insert(self):
        published = []
        await _ingestor(published=published).ingest(_std())

        assert len(published) == 1
        assert published[0]["platform"] == "whatsapp"
        assert published[0]["message_id"] == "m1"

    @pytest.mark.asyncio
    async def test_missing_character_skips_instead_of_crashing(self):
        mongo = FakeMongo()
        dao = FakeUserDAO(characters=[])
        result = await _ingestor(dao, mongo).ingest(_std())

        assert result is None
        assert mongo.inserted == []

    @pytest.mark.asyncio
    async def test_character_without_whatsapp_platform_is_rejected(self):
        mongo = FakeMongo()
        dao = FakeUserDAO(
            characters=[{"_id": "c1", "name": "coke", "platforms": {"wechat": {}}}]
        )
        result = await _ingestor(dao, mongo).ingest(_std())

        assert result is None
        assert mongo.inserted == []

    @pytest.mark.asyncio
    async def test_empty_text_is_dropped(self):
        mongo = FakeMongo()
        result = await _ingestor(mongo=mongo).ingest(_std(content=""))

        assert result is None
        assert mongo.inserted == []

    @pytest.mark.asyncio
    async def test_unsupported_type_is_dropped_not_stored_as_placeholder(self):
        mongo = FakeMongo()
        result = await _ingestor(mongo=mongo).ingest(
            _std(message_type=MessageType.VOICE, content="[语音]")
        )

        assert result is None
        assert mongo.inserted == []


class TestIngestDoesNotBlockTheEventLoop:
    @pytest.mark.asyncio
    async def test_slow_mongo_does_not_freeze_the_loop(self):
        """入口的 Mongo 调用是同步的 pymongo，而 ingest 跑在 webhook 的
        async 路径上（aiohttp handler → handle_webhook → _emit_message）。

        去重那一发 `find_one({"metadata.new_msg_id": ...})` **没有索引**，
        在 inputmessages 上是全集合扫描——集合一大就是几百毫秒起步。
        直接在 loop 上跑，webhook 收不了新消息，同一个 loop 上的出口
        worker 也发不出消息。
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
        await _ingestor(mongo=SlowMongo()).ingest(_std())
        during = len(ticks)
        beat.cancel()

        assert during >= 10, f"事件循环被阻塞了，ingest 期间只跳了 {during} 次"


class TestPublishRespectsQueueMode:
    def test_poll_mode_skips_redis_entirely(self, monkeypatch):
        """queue_mode 默认是 "poll"（message_processor.py:668），部署里
        大多没有 Redis。默认 publish 每条消息都去连一次再降级，会在日志里
        刷一行 warning——把"正常配置"渲染成"每条消息都出错"的样子。
        """
        import connector.whatsapp.whatsapp_input as wi

        monkeypatch.setitem(wi.CONF, "queue_mode", "poll")
        attempted = []
        monkeypatch.setattr(wi, "_publish_via_redis", lambda e: attempted.append(e))

        wi._default_publish(
            {"message_id": "m1", "platform": "whatsapp", "timestamp": 1}
        )
        assert attempted == []

    def test_redis_mode_still_publishes(self, monkeypatch):
        import connector.whatsapp.whatsapp_input as wi

        monkeypatch.setitem(wi.CONF, "queue_mode", "redis")
        attempted = []
        monkeypatch.setattr(wi, "_publish_via_redis", lambda e: attempted.append(e))

        wi._default_publish(
            {"message_id": "m1", "platform": "whatsapp", "timestamp": 1}
        )
        assert len(attempted) == 1
