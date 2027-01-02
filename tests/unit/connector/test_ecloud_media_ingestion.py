import sys
from types import ModuleType


def image_message():
    return {
        "account": "15618861103",
        "data": {
            "content": "<msg><img /></msg>",
            "fromUser": "wxid-user-1",
            "msgId": 123,
            "newMsgId": 456,
            "timestamp": 1785841200,
            "toUser": "wxid-bot",
            "wId": "wid",
        },
        "messageType": "60002",
        "wcId": "wxid-bot",
    }


def voice_message():
    return {
        "account": "15618861103",
        "data": {
            "bufId": 123,
            "fromUser": "wxid-user-1",
            "length": 2048,
            "msgId": 124,
            "newMsgId": 457,
            "timestamp": 1785841200,
            "toUser": "wxid-bot",
            "voiceLength": 3000,
            "wId": "wid",
        },
        "messageType": "60004",
        "wcId": "wxid-bot",
    }


def test_vision_failure_is_explicit(monkeypatch):
    from connector.ecloud import ecloud_adapter

    monkeypatch.setattr(
        ecloud_adapter.EcloudApi,
        "get_message_image",
        lambda payload: {"code": "1000", "data": {"url": "https://temp/image"}},
    )
    def fail_image_recognition(prompt, url):
        raise RuntimeError("vision down")

    ark = ModuleType("framework.tool.image2text.ark")
    ark.ark_image2text = fail_image_recognition
    monkeypatch.setitem(sys.modules, ark.__name__, ark)

    result = ecloud_adapter.ecloud_message_to_std(image_message())

    assert result["message"] == "[图片识别失败]"
    assert result["metadata"]["media_model_error"] == "图片识别失败"


def test_voice_asr_failure_is_explicit_and_temp_file_is_removed(monkeypatch, tmp_path):
    from connector.ecloud import ecloud_adapter
    from framework.tool.voice2text import model_asr

    temp_voice = tmp_path / "voice.silk"
    temp_voice.write_bytes(b"voice")
    monkeypatch.setattr(
        ecloud_adapter.EcloudApi,
        "get_message_voice",
        lambda payload: {"code": "1000", "data": {"url": "https://temp/voice"}},
    )
    monkeypatch.setattr(
        ecloud_adapter, "_download_temp_media", lambda url, suffix: str(temp_voice)
    )
    monkeypatch.setattr(model_asr, "voice_to_text", lambda path: None)

    result = ecloud_adapter.ecloud_message_to_std(voice_message())

    assert result["message"] == "（她发来一条语音，系统没能转写出内容）"
    assert result["metadata"]["media_model_error"] == "语音识别失败"
    assert not temp_voice.exists()
    assert "file_path" not in result["metadata"]
