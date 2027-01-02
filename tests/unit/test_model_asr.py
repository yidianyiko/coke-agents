from pathlib import Path
from unittest.mock import Mock

import pytest


def _load_module(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "test-key")
    monkeypatch.setenv("SILICONFLOW_BASE_URL", "https://sf.test/v1/")
    monkeypatch.setenv("COKE_ASR_MODEL", "test-asr-model")
    monkeypatch.setenv("COKE_MEDIA_MODEL_TIMEOUT_S", "12.5")

    from framework.tool.voice2text import model_asr

    return model_asr


def test_voice_to_text_posts_decoded_wav_multipart(monkeypatch, tmp_path):
    module = _load_module(monkeypatch)
    source_file = tmp_path / "voice.silk"
    source_file.write_bytes(b"silk-data")
    wav_bytes = b"RIFF test wav"

    def _fake_silk_to_wav(silk: str, wav: str, rate: int = 16000) -> None:
        Path(wav).write_bytes(wav_bytes)

    monkeypatch.setattr(module.pilk, "silk_to_wav", _fake_silk_to_wav)

    response = Mock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"text": " hello "}
    client = Mock()
    client.post.return_value = response
    client_factory = Mock(return_value=client)
    monkeypatch.setattr(module.httpx, "Client", client_factory)

    result = module.voice_to_text(str(source_file))

    assert result == "hello"
    client_factory.assert_called_once_with(timeout=12.5)
    client.post.assert_called_once()
    url = client.post.call_args.args[0]
    kwargs = client.post.call_args.kwargs
    assert url == "https://sf.test/v1/audio/transcriptions"
    assert kwargs["headers"] == {"Authorization": "Bearer test-key"}
    assert kwargs["data"] == {"model": "test-asr-model"}
    filename, uploaded_bytes, mime_type = kwargs["files"]["file"]
    assert filename == "voice.silk.wav"
    assert uploaded_bytes == wav_bytes
    assert mime_type == "audio/wav"
    assert kwargs["timeout"] == 12.5
    assert not Path(f"{source_file}.wav").exists()


def test_voice_to_text_returns_none_on_http_error(monkeypatch, tmp_path):
    module = _load_module(monkeypatch)
    source_file = tmp_path / "voice.silk"
    source_file.write_bytes(b"silk-data")

    def _fake_silk_to_wav(silk: str, wav: str, rate: int = 16000) -> None:
        Path(wav).write_bytes(b"wav")

    monkeypatch.setattr(module.pilk, "silk_to_wav", _fake_silk_to_wav)

    response = Mock()
    response.raise_for_status.side_effect = RuntimeError("boom")
    client = Mock()
    client.post.return_value = response
    monkeypatch.setattr(module.httpx, "Client", Mock(return_value=client))

    assert module.voice_to_text(str(source_file)) is None
    assert not Path(f"{source_file}.wav").exists()


def test_voice_to_text_returns_none_on_json_parse_error(monkeypatch, tmp_path):
    module = _load_module(monkeypatch)
    source_file = tmp_path / "voice.silk"
    source_file.write_bytes(b"silk-data")

    def _fake_silk_to_wav(silk: str, wav: str, rate: int = 16000) -> None:
        Path(wav).write_bytes(b"wav")

    monkeypatch.setattr(module.pilk, "silk_to_wav", _fake_silk_to_wav)

    response = Mock()
    response.raise_for_status.return_value = None
    response.json.side_effect = ValueError("not json")
    client = Mock()
    client.post.return_value = response
    monkeypatch.setattr(module.httpx, "Client", Mock(return_value=client))

    assert module.voice_to_text(str(source_file)) is None
    assert not Path(f"{source_file}.wav").exists()


@pytest.mark.integration
def test_real_siliconflow_asr_requires_network_and_api_key():
    pytest.skip("Manual integration test placeholder; mocked unit tests cover CI.")
