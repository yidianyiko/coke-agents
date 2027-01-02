# -*- coding: utf-8 -*-
"""适配器 ↔ 入口 的接缝：真 Evolution 报文一路走到 inputmessages。

之前两层各测各的，**中间那道缝没人管**：

- `test_whatsapp_input.py` 手工构造 `StandardMessage(metadata={"pushName": "阿伟"})`
  来验证"入口会用 pushName 当昵称"——绿。
- `test_evolution_adapter.py` 验证 `to_standard` 的各个字段——也绿。
- 但 `to_standard` **从来没往 metadata 里放过 pushName**。

结果是线上每个 WhatsApp 用户的昵称都是空的，`name` 退化成手机号，
她会当面叫用户"8615201780593"。2026-08-25 真机对话后从库里发现的。

所以这个文件里的每条用例都从**真 webhook 报文**出发，不许手工构造
StandardMessage——手工构造正是当初把这道缝盖住的东西。
"""

import pytest

from connector.adapters.whatsapp.evolution_adapter import EvolutionAdapter
from connector.whatsapp.whatsapp_input import WhatsAppIngestor
from tests.unit.connector.whatsapp.test_whatsapp_input import FakeMongo, FakeUserDAO

pytestmark = pytest.mark.unit


def _adapter():
    return EvolutionAdapter(
        api_base="http://127.0.0.1:8082",
        api_key="k",
        instance_name="coke",
        webhook_url="http://127.0.0.1:8081/webhook/whatsapp",
    )


def _raw(**overrides):
    """一条真实形状的 messages.upsert data（照线上抓到的字段）。"""
    base = {
        "key": {
            "remoteJid": "8615201780593@s.whatsapp.net",
            "fromMe": False,
            "id": "3EB0C767D26B8A4F1B2C",
        },
        "pushName": "一点一渴",
        "message": {"conversation": "看到啦"},
        "messageTimestamp": 1787624784,
    }
    base.update(overrides)
    return base


class TestPushNameSurvivesTheSeam:
    def test_adapter_puts_push_name_into_metadata(self):
        std = _adapter().to_standard(_raw())
        assert std.metadata.get("pushName") == "一点一渴"

    @pytest.mark.asyncio
    async def test_new_user_gets_the_real_display_name(self):
        dao = FakeUserDAO(users=[])
        ingestor = WhatsAppIngestor(
            user_dao=dao,
            mongo=FakeMongo(),
            publish=lambda e: None,
            character_alias="coke",
        )
        await ingestor.ingest(_adapter().to_standard(_raw()))

        created = dao.created[0]
        assert created["platforms"]["whatsapp"]["nickname"] == "一点一渴"
        assert (
            created["name"] == "一点一渴"
        ), "name 退化成手机号时，她会当面叫用户的号码"

    @pytest.mark.asyncio
    async def test_missing_push_name_still_falls_back_to_the_number(self):
        dao = FakeUserDAO(users=[])
        raw = _raw()
        del raw["pushName"]
        ingestor = WhatsAppIngestor(
            user_dao=dao,
            mongo=FakeMongo(),
            publish=lambda e: None,
            character_alias="coke",
        )
        await ingestor.ingest(_adapter().to_standard(raw))

        assert dao.created[0]["name"] == "8615201780593"


class TestTheWholeSeam:
    @pytest.mark.asyncio
    async def test_raw_payload_lands_as_a_correct_inputmessage(self):
        mongo = FakeMongo()
        ingestor = WhatsAppIngestor(
            user_dao=FakeUserDAO(),
            mongo=mongo,
            publish=lambda e: None,
            character_alias="coke",
        )
        await ingestor.ingest(_adapter().to_standard(_raw()))

        doc = mongo.inserted[0][1]
        assert doc["platform"] == "whatsapp"
        assert doc["message"] == "看到啦"
        assert doc["message_type"] == "text"
        assert doc["input_timestamp"] == 1787624784
        assert doc["metadata"]["new_msg_id"] == "3EB0C767D26B8A4F1B2C"
        assert doc["chatroom_name"] is None

    @pytest.mark.asyncio
    async def test_group_payload_keeps_the_chatroom_and_real_sender(self):
        mongo = FakeMongo()
        raw = _raw(
            key={
                "remoteJid": "120363000000000000@g.us",
                "participant": "8615201780593@s.whatsapp.net",
                "fromMe": False,
                "id": "GROUPMSG1",
            }
        )
        ingestor = WhatsAppIngestor(
            user_dao=FakeUserDAO(),
            mongo=mongo,
            publish=lambda e: None,
            character_alias="coke",
        )
        await ingestor.ingest(_adapter().to_standard(raw))

        doc = mongo.inserted[0][1]
        assert doc["chatroom_name"] == "120363000000000000@g.us"
        assert doc["metadata"]["original_sender_jid"] == (
            "8615201780593@s.whatsapp.net"
        )


class TestNicknameBackfill:
    """昵称只在建档时写一次，所以 pushName 那个 bug 期间建的用户会**永远**
    顶着手机号——修了代码也自愈不了。

    补写只在昵称为空时发生，正常情况下一次都不会多写。
    """

    @pytest.mark.asyncio
    async def test_empty_nickname_gets_backfilled(self):
        dao = FakeUserDAO(
            users=[
                {
                    "_id": "u-old",
                    "name": "8615201780593",
                    "platforms": {
                        "whatsapp": {
                            "id": "8615201780593@s.whatsapp.net",
                            "account": "8615201780593",
                            "nickname": "",
                        }
                    },
                }
            ]
        )
        ingestor = WhatsAppIngestor(
            user_dao=dao,
            mongo=FakeMongo(),
            publish=lambda e: None,
            character_alias="coke",
        )
        await ingestor.ingest(_adapter().to_standard(_raw()))

        assert dao.updated, "昵称是空的，应该补写"
        uid, update = dao.updated[-1]
        assert uid == "u-old"
        assert update["platforms.whatsapp.nickname"] == "一点一渴"
        assert update["name"] == "一点一渴"

    @pytest.mark.asyncio
    async def test_existing_nickname_is_never_touched(self):
        dao = FakeUserDAO(
            users=[
                {
                    "_id": "u-old",
                    "name": "老王",
                    "platforms": {
                        "whatsapp": {
                            "id": "8615201780593@s.whatsapp.net",
                            "nickname": "老王",
                        }
                    },
                }
            ]
        )
        ingestor = WhatsAppIngestor(
            user_dao=dao,
            mongo=FakeMongo(),
            publish=lambda e: None,
            character_alias="coke",
        )
        await ingestor.ingest(_adapter().to_standard(_raw()))

        assert dao.updated == [], "已有昵称不该被覆盖"

    @pytest.mark.asyncio
    async def test_no_push_name_means_no_write(self):
        dao = FakeUserDAO(
            users=[
                {
                    "_id": "u-old",
                    "name": "8615201780593",
                    "platforms": {
                        "whatsapp": {
                            "id": "8615201780593@s.whatsapp.net",
                            "nickname": "",
                        }
                    },
                }
            ]
        )
        raw = _raw()
        del raw["pushName"]
        ingestor = WhatsAppIngestor(
            user_dao=dao,
            mongo=FakeMongo(),
            publish=lambda e: None,
            character_alias="coke",
        )
        await ingestor.ingest(_adapter().to_standard(raw))

        assert dao.updated == []
