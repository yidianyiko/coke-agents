import queue

from agent.utils import message_util
from connector.terminal import terminal_chat


class FakeMongo:
    def __init__(self, outputs=None):
        self.outputs = list(outputs or [])
        self.inserted = []

    def find_many(self, collection, query):
        if collection == "outputmessages":
            return list(self.outputs)
        return []

    def insert_one(self, collection, document):
        self.inserted.append((collection, document.copy()))
        return "66b23b0c0123456789abcdef"


def test_background_poll_queues_output_without_writing_to_tty(monkeypatch, capsys):
    output = {
        "_id": "out-1",
        "status": "pending",
        "expect_output_timestamp": 1,
        "message_type": "text",
        "message": "不会打断中文输入法",
    }
    fake_mongo = FakeMongo([output])
    saved = []
    monkeypatch.setattr(terminal_chat, "mongo", fake_mongo)
    monkeypatch.setattr(terminal_chat, "output_queue", queue.Queue())
    monkeypatch.setattr(terminal_chat, "queued_output_ids", set())
    monkeypatch.setattr(terminal_chat, "save_outputmessage", saved.append)

    assert terminal_chat.poll_output_messages_once() == 1

    assert capsys.readouterr().out == ""
    assert terminal_chat.output_queue.qsize() == 1
    assert saved == []

    assert terminal_chat.poll_output_messages_once() == 0

    assert terminal_chat.drain_output_queue() == 1
    assert "不会打断中文输入法" in capsys.readouterr().out
    assert saved[0]["status"] == "handled"


def test_background_delivery_displays_due_output_immediately(monkeypatch, capsys):
    fake_mongo = FakeMongo()
    monkeypatch.setattr(message_util, "MongoDBBase", lambda: fake_mongo)
    output = message_util.send_message_via_context(
        {
            "conversation": {"platform": "wechat", "chatroom_name": None},
            "character": {"_id": terminal_chat.CHARACTER_ID},
            "user": {"_id": terminal_chat.USER_ID},
            "message_source": "reminder",
        },
        message="到点了，喝水吧",
        expect_output_timestamp=1,
    )
    assert fake_mongo.inserted[0][1]["source"] == "reminder"
    fake_mongo.outputs.append(output)
    saved = []
    monkeypatch.setattr(terminal_chat, "mongo", fake_mongo)
    monkeypatch.setattr(terminal_chat, "output_queue", queue.Queue())
    monkeypatch.setattr(terminal_chat, "queued_output_ids", set())
    monkeypatch.setattr(terminal_chat, "save_outputmessage", saved.append)

    queued, displayed = terminal_chat.deliver_due_outputs_once()

    assert (queued, displayed) == (1, 1)
    displayed_text = capsys.readouterr().out
    assert "到点了，喝水吧" in displayed_text
    assert "[提醒消息]" in displayed_text
    assert saved[0]["status"] == "handled"


def test_send_message_preserves_chinese_input_exactly(monkeypatch):
    fake_mongo = FakeMongo()
    monkeypatch.setattr(terminal_chat, "mongo", fake_mongo)
    monkeypatch.setattr(terminal_chat, "redis_client", None)
    text = "设置一个每天下午三点四十散步的提醒，顺便记一下今天的感受"

    _, message_id = terminal_chat.send_message(text)

    assert message_id == "66b23b0c0123456789abcdef"
    assert fake_mongo.inserted[0][1]["message"] == text
