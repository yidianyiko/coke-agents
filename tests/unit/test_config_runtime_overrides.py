import pytest

from conf.config import _apply_runtime_overrides


def test_runtime_overrides_isolate_local_service_endpoints(monkeypatch):
    conf = {
        "default_character_alias": "coke",
        "mongodb": {
            "mongodb_ip": "127.0.0.1",
            "mongodb_port": "27017",
            "mongodb_name": "mymongo",
        },
        "redis": {"host": "127.0.0.1", "port": 6379, "db": 0},
    }
    monkeypatch.setenv("COKE_MONGODB_HOST", "127.0.0.1")
    monkeypatch.setenv("COKE_MONGODB_PORT", "27018")
    monkeypatch.setenv("COKE_MONGODB_NAME", "coke_local_manual")
    monkeypatch.setenv("COKE_REDIS_PORT", "6380")
    monkeypatch.setenv("COKE_REDIS_DB", "9")
    monkeypatch.setenv("COKE_QUEUE_MODE", "poll")

    result = _apply_runtime_overrides(conf)

    assert result["mongodb"] == {
        "mongodb_ip": "127.0.0.1",
        "mongodb_port": "27018",
        "mongodb_name": "coke_local_manual",
    }
    assert result["redis"]["port"] == 6380
    assert result["redis"]["db"] == 9
    assert result["queue_mode"] == "poll"


def test_runtime_override_rejects_unknown_queue_mode(monkeypatch):
    monkeypatch.setenv("COKE_QUEUE_MODE", "production")

    with pytest.raises(ValueError, match="poll or redis"):
        _apply_runtime_overrides({})
