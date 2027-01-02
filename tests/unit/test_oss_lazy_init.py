# -*- coding: utf-8 -*-
import importlib

import pytest


def test_import_does_not_require_oss_credentials(monkeypatch, caplog):
    monkeypatch.delenv("OSS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("OSS_ACCESS_KEY_SECRET", raising=False)
    caplog.set_level("WARNING")

    import util.oss

    oss = importlib.reload(util.oss)

    assert "not initialized" in repr(oss.bucket)
    assert "OSS media operations are disabled at startup" in caplog.text


def test_first_media_operation_reports_missing_credentials(monkeypatch):
    monkeypatch.delenv("OSS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("OSS_ACCESS_KEY_SECRET", raising=False)

    import util.oss

    oss = importlib.reload(util.oss)

    with pytest.raises(RuntimeError, match="OSS media operations are unavailable"):
        oss.bucket.sign_url("GET", "example.silk", 60)
