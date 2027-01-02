# -*- coding: utf-8 -*-
"""config.json 的 `${VAR:默认值}` 语法。

conf/config.json 的 whatsapp 段整段都用这个写法：

    "api_base": "${WHATSAPP_EVOLUTION_API_BASE:http://localhost:8080}"

但加载器的正则是 `\\$\\{([^}]+)\\}`——冒号后面的默认值被一起吃进了变量名，
`os.getenv("WHATSAPP_EVOLUTION_API_BASE:http://localhost:8080")` 当然是
None，于是**原样保留占位符**。结果是拿字面量
`${WHATSAPP_EVOLUTION_API_BASE:http://localhost:8080}/instance/create`
去请求，URL 编码后长这样：

    $%7BWHATSAPP_EVOLUTION_API_BASE:http://localhost:8080%7D/instance/create

不是崩溃，是每个请求都打到一个不存在的主机上。2026-08-22 部署时撞见。
"""

import pytest

from conf.config import _expand_env_vars

pytestmark = pytest.mark.unit


class TestPlainPlaceholder:
    def test_set_var_is_expanded(self, monkeypatch):
        monkeypatch.setenv("COKE_TEST_X", "hello")
        assert _expand_env_vars("${COKE_TEST_X}") == "hello"

    def test_unset_var_without_default_keeps_placeholder(self, monkeypatch):
        monkeypatch.delenv("COKE_TEST_MISSING", raising=False)
        assert _expand_env_vars("${COKE_TEST_MISSING}") == "${COKE_TEST_MISSING}"


class TestDefaultValue:
    def test_unset_var_falls_back_to_default(self, monkeypatch):
        monkeypatch.delenv("COKE_TEST_MISSING", raising=False)
        assert _expand_env_vars("${COKE_TEST_MISSING:fallback}") == "fallback"

    def test_set_var_beats_the_default(self, monkeypatch):
        monkeypatch.setenv("COKE_TEST_X", "real")
        assert _expand_env_vars("${COKE_TEST_X:fallback}") == "real"

    def test_default_may_contain_colons(self, monkeypatch):
        monkeypatch.delenv("COKE_TEST_MISSING", raising=False)
        assert (
            _expand_env_vars("${COKE_TEST_MISSING:http://localhost:8080}")
            == "http://localhost:8080"
        )

    def test_empty_default_yields_empty_string(self, monkeypatch):
        monkeypatch.delenv("COKE_TEST_MISSING", raising=False)
        assert _expand_env_vars("${COKE_TEST_MISSING:}") == ""

    def test_placeholder_inside_a_longer_string(self, monkeypatch):
        monkeypatch.delenv("COKE_TEST_MISSING", raising=False)
        assert (
            _expand_env_vars("${COKE_TEST_MISSING:http://h:1}/instance/create")
            == "http://h:1/instance/create"
        )

    def test_expansion_recurses_into_dicts_and_lists(self, monkeypatch):
        monkeypatch.delenv("COKE_TEST_MISSING", raising=False)
        out = _expand_env_vars(
            {"a": ["${COKE_TEST_MISSING:x}"], "b": {"c": "${COKE_TEST_MISSING:y}"}}
        )
        assert out == {"a": ["x"], "b": {"c": "y"}}


class TestTheActualWhatsappConfig:
    def test_whatsapp_api_base_never_stays_a_literal_placeholder(self, monkeypatch):
        """真配置过一遍：任何一个还留着 `${` 的值都会变成请求 URL 的一部分。"""
        monkeypatch.delenv("WHATSAPP_EVOLUTION_API_BASE", raising=False)
        monkeypatch.delenv("WHATSAPP_EVOLUTION_INSTANCE", raising=False)
        monkeypatch.delenv("WHATSAPP_EVOLUTION_WEBHOOK_URL", raising=False)

        import json
        from pathlib import Path

        raw = json.loads(Path("src/conf/config.json").read_text())
        expanded = _expand_env_vars(raw["whatsapp"]["evolution"])

        for key in ("api_base", "instance_name", "webhook_url"):
            assert "${" not in expanded[key], f"{key} 还是字面占位符: {expanded[key]}"
