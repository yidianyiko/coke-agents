# -*- coding: utf-8 -*-
"""WhatsApp 标准消息 ↔ Mongo 文档的纯转换。

这一层不碰库、不碰网络，是入口/出口两条路共用的形状约定：
inputmessages / outputmessages 的字段名与 ecloud 那条线**必须一字不差**，
否则 MessageAcquirer 取件时按 platform 取不到人（message_processor.py:319）。
"""

import pytest

from connector.channel.types import ChatType, MessageType, StandardMessage
from connector.whatsapp.whatsapp_message import (
    jid_to_number,
    outputmessage_to_send_params,
    std_to_inputmessage,
)

pytestmark = pytest.mark.unit


def _std(**overrides) -> StandardMessage:
    base = dict(
        message_id="3EB0C767D26B8A4F1B2C",
        platform="whatsapp",
        chat_type=ChatType.PRIVATE,
        from_user="8613800138000@s.whatsapp.net",
        to_user="bot",
        message_type=MessageType.TEXT,
        content="在吗",
        timestamp=1755800000,
        metadata={"evolution_remote_jid": "8613800138000@s.whatsapp.net"},
    )
    base.update(overrides)
    return StandardMessage(**base)


class TestJidToNumber:
    def test_strips_private_suffix(self):
        assert jid_to_number("8613800138000@s.whatsapp.net") == "8613800138000"

    def test_strips_group_suffix(self):
        assert jid_to_number("120363000000000000@g.us") == "120363000000000000"

    def test_bare_number_passes_through(self):
        assert jid_to_number("8613800138000") == "8613800138000"

    def test_none_is_none(self):
        assert jid_to_number(None) is None


class TestStdToInputmessage:
    def test_text_shape_matches_ecloud_contract(self):
        doc = std_to_inputmessage(_std(), from_user_id="u1", to_user_id="c1")

        assert doc["platform"] == "whatsapp"
        assert doc["status"] == "pending"
        assert doc["handled_timestamp"] is None
        assert doc["from_user"] == "u1"
        assert doc["to_user"] == "c1"
        assert doc["message_type"] == "text"
        assert doc["message"] == "在吗"
        assert doc["input_timestamp"] == 1755800000
        assert doc["chatroom_name"] is None

    def test_message_id_lands_in_new_msg_id_for_dedup(self):
        doc = std_to_inputmessage(_std(), from_user_id="u1", to_user_id="c1")
        assert doc["metadata"]["new_msg_id"] == "3EB0C767D26B8A4F1B2C"

    def test_group_message_carries_chatroom_and_sender(self):
        doc = std_to_inputmessage(
            _std(
                chat_type=ChatType.GROUP,
                chatroom_id="120363000000000000@g.us",
                from_user="8613800138000@s.whatsapp.net",
            ),
            from_user_id="u1",
            to_user_id="c1",
        )
        assert doc["chatroom_name"] == "120363000000000000@g.us"
        assert doc["metadata"]["original_sender_jid"] == (
            "8613800138000@s.whatsapp.net"
        )

    def test_image_keeps_vision_text_as_message(self):
        doc = std_to_inputmessage(
            _std(
                message_type=MessageType.IMAGE,
                content="一只橘猫趴在窗台上",
                media_url="data:image/jpeg;base64,AAAA",
            ),
            from_user_id="u1",
            to_user_id="c1",
        )
        assert doc["message_type"] == "image"
        assert doc["message"] == "一只橘猫趴在窗台上"

    def test_image_data_uri_is_not_persisted_into_mongo(self):
        doc = std_to_inputmessage(
            _std(
                message_type=MessageType.IMAGE,
                content="一只橘猫",
                media_url="data:image/jpeg;base64," + "A" * 10000,
            ),
            from_user_id="u1",
            to_user_id="c1",
        )
        assert "data:image" not in repr(doc)

    def test_reply_context_is_preserved(self):
        doc = std_to_inputmessage(
            _std(reply_to_id="ABC", reply_to_content="昨天说的那个"),
            from_user_id="u1",
            to_user_id="c1",
        )
        assert doc["metadata"]["reference"]["text"] == "昨天说的那个"


class TestOutputmessageToSendParams:
    def _user(self, **platforms):
        return {"_id": "u1", "platforms": {"whatsapp": platforms}}

    def test_text_to_private_number(self):
        params = outputmessage_to_send_params(
            {
                "message_type": "text",
                "message": "我在",
                "chatroom_name": None,
                "metadata": {},
            },
            self._user(id="8613800138000@s.whatsapp.net"),
        )
        assert params["number"] == "8613800138000"
        assert params["message_type"] == "text"
        assert params["text"] == "我在"

    def test_group_reply_goes_to_chatroom_not_user(self):
        params = outputmessage_to_send_params(
            {
                "message_type": "text",
                "message": "我在",
                "chatroom_name": "120363000000000000@g.us",
                "metadata": {},
            },
            self._user(id="8613800138000@s.whatsapp.net"),
        )
        assert params["number"] == "120363000000000000@g.us"

    def test_image_uses_metadata_url(self):
        params = outputmessage_to_send_params(
            {
                "message_type": "image",
                "message": "给你看",
                "chatroom_name": None,
                "metadata": {"url": "https://oss.example.com/a.png"},
            },
            self._user(id="8613800138000"),
        )
        assert params["message_type"] == "image"
        assert params["media_url"] == "https://oss.example.com/a.png"
        assert params["caption"] == "给你看"

    def test_missing_whatsapp_id_raises_loudly(self):
        with pytest.raises(ValueError, match="whatsapp"):
            outputmessage_to_send_params(
                {
                    "message_type": "text",
                    "message": "我在",
                    "chatroom_name": None,
                    "metadata": {},
                },
                {"_id": "u1", "platforms": {}},
            )

    def test_voice_goes_out_as_audio(self):
        params = outputmessage_to_send_params(
            {
                "message_type": "voice",
                "message": "我在呀",
                "chatroom_name": None,
                "metadata": {"url": "https://oss.example.com/a.ogg"},
            },
            self._user(id="8613800138000"),
        )
        assert params["message_type"] == "voice"
        assert params["media_url"] == "https://oss.example.com/a.ogg"

    def test_voice_without_url_degrades_to_text(self):
        params = outputmessage_to_send_params(
            {
                "message_type": "voice",
                "message": "我在呀",
                "chatroom_name": None,
                "metadata": {},
            },
            self._user(id="8613800138000"),
        )
        assert params["message_type"] == "text"
        assert params["text"] == "我在呀"
