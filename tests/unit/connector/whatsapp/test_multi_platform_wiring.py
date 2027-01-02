# -*- coding: utf-8 -*-
"""接线钉：让 WhatsApp 那条路真的能被走到。

两个钉子都是"我以为的那条路根本没被执行/执行在别处"那一族（CLAUDE.md
观察点纪律），而且都**不会以异常的形式暴露**：

1. agent_handler 的模块级 `platform` 全局：WhatsApp 会话的打断检测会拿
   `"wechat"` 去查 inputmessages，查空，于是**永远判定"没有新消息"**——
   静默地把打断功能对 WhatsApp 关掉，日志上一片安静。
2. EvolutionAdapter 的 `/v1/` 前缀：docker-compose.evolution.yml 拉的是
   v2.x 镜像，start.sh:195 用的已经是无前缀路径。带 v1 的请求全部 404，
   而 send_text 把非 200 吞成 `return False`。
"""

import pytest

pytestmark = pytest.mark.unit


class TestPlatformIsPerConversation:
    def test_agent_handler_has_no_module_level_platform_global(self):
        from agent.runner import agent_handler

        assert not hasattr(agent_handler, "platform"), (
            "agent_handler.platform 是模块级常量（CONF['default_platform']），"
            "它一旦存在就会漏进 is_new_message_coming_in 的调用点，"
            "把 WhatsApp 会话的打断检测指到微信上。平台必须随会话走："
            "context['conversation']['platform']。"
        )

    def test_resolve_platform_reads_the_conversation(self):
        from agent.runner.agent_handler import resolve_platform

        context = {"conversation": {"platform": "whatsapp"}}
        assert resolve_platform(context) == "whatsapp"

    def test_resolve_platform_falls_back_to_default_when_absent(self):
        from agent.runner.agent_handler import resolve_platform

        assert resolve_platform({"conversation": {}}) == "wechat"
        assert resolve_platform({}) == "wechat"


class TestEvolutionApiV2Paths:
    def _adapter(self):
        from connector.adapters.whatsapp.evolution_adapter import EvolutionAdapter

        return EvolutionAdapter(
            api_base="http://localhost:8082",
            api_key="k",
            instance_name="coke",
            webhook_url="http://localhost:8081/webhook/whatsapp",
        )

    def test_send_text_endpoint_has_no_version_prefix(self):
        adapter = self._adapter()
        assert (
            adapter.send_text_endpoint()
            == "http://localhost:8082/message/sendText/coke"
        )

    def test_instance_endpoints_have_no_version_prefix(self):
        adapter = self._adapter()
        for url in (
            adapter.instance_create_endpoint(),
            adapter.instance_connect_endpoint(),
            adapter.connection_state_endpoint(),
            adapter.webhook_set_endpoint(),
        ):
            assert "/v1/" not in url, f"v2.x 没有 /v1 前缀: {url}"
            assert url.startswith("http://localhost:8082/")

    def test_media_base64_endpoint_exists(self):
        adapter = self._adapter()
        assert (
            adapter.media_base64_endpoint()
            == "http://localhost:8082/chat/getBase64FromMediaMessage/coke"
        )


class TestConnectionStateIsNested:
    """Evolution v2 的 connectionState 把 state 嵌在 `instance` 里：

        {"instance": {"instanceName": "coke", "state": "connecting"}}

    适配器读的是顶层 `status.get("state", "")`，拿到空字符串，于是走进
    "实例不存在，尝试创建" 分支，被 Evolution 用 403 "already in use" 顶回来。

    致命的地方不是那条 403 日志，是它的连带后果：create_instance() 抛异常
    → start() 的 try 块提前退出 → **setup_webhook() 永远不执行**。
    Evolution 那边没有登记我们的 webhook（`/webhook/find/coke` 返回 null），
    用户发来的消息一条都到不了。服务看着是健康的：health 200，适配器
    running: true，只是永远收不到东西。

    2026-08-22 部署到测试服务器时撞见。
    """

    def _adapter(self):
        from connector.adapters.whatsapp.evolution_adapter import EvolutionAdapter

        return EvolutionAdapter(
            api_base="http://127.0.0.1:8082",
            api_key="k",
            instance_name="coke",
            webhook_url="http://127.0.0.1:8081/webhook/whatsapp",
        )

    def test_reads_state_from_the_nested_instance_object(self):
        adapter = self._adapter()
        payload = {"instance": {"instanceName": "coke", "state": "connecting"}}
        assert adapter.extract_connection_state(payload) == "connecting"

    def test_open_state_is_read(self):
        adapter = self._adapter()
        assert (
            adapter.extract_connection_state({"instance": {"state": "open"}}) == "open"
        )

    def test_flat_shape_still_works(self):
        adapter = self._adapter()
        assert adapter.extract_connection_state({"state": "open"}) == "open"

    def test_missing_instance_yields_empty_not_a_crash(self):
        adapter = self._adapter()
        assert adapter.extract_connection_state({}) == ""
        assert adapter.extract_connection_state({"error": "not found"}) == ""

    def test_connecting_is_not_treated_as_nonexistent(self):
        adapter = self._adapter()
        state = adapter.extract_connection_state({"instance": {"state": "connecting"}})
        assert state in ("close", "connecting"), "connecting 应该落进'去连接'那一档"


class TestWebhookPayloadShape:
    """Evolution v2 的 /webhook/set 要的是**嵌套** + camelCase：

        {"webhook": {"enabled": true, "url": ..., "byEvents": false,
                     "base64": false, "events": [...]}}

    适配器发的是 v1 的平形状（`url` / `webhook_by_events` 在顶层），
    v2 用 400 顶回来：`instance requires property "webhook"`。

    表现和上一条一样：Evolution 那边没有回调地址，消息永远到不了，
    而服务体征全绿。2026-08-22 部署时用 curl 逐个形状试出来的。
    """

    def _adapter(self):
        from connector.adapters.whatsapp.evolution_adapter import EvolutionAdapter

        return EvolutionAdapter(
            api_base="http://127.0.0.1:8082",
            api_key="k",
            instance_name="coke",
            webhook_url="http://127.0.0.1:8081/webhook/whatsapp",
        )

    def test_payload_is_nested_under_webhook(self):
        body = self._adapter().webhook_set_payload()
        assert "webhook" in body, "v2 要求整个配置嵌在 webhook 键下"
        assert "url" not in body, "平铺的 url 会被 v2 拒掉"

    def test_url_and_enabled_are_inside(self):
        inner = self._adapter().webhook_set_payload()["webhook"]
        assert inner["url"] == "http://127.0.0.1:8081/webhook/whatsapp"
        assert inner["enabled"] is True

    def test_camel_case_keys_not_snake_case(self):
        inner = self._adapter().webhook_set_payload()["webhook"]
        assert "byEvents" in inner
        assert "webhook_by_events" not in inner

    def test_messages_upsert_is_subscribed(self):
        inner = self._adapter().webhook_set_payload()["webhook"]
        assert "MESSAGES_UPSERT" in inner["events"]


class TestSuccessStatusCodes:
    """Evolution v2 对写操作返回 **201**，不是 200。

    setup_webhook 只认 200，于是一次成功的注册被记成
    `Webhook 配置失败: 201, {...id, url, enabled: true...}`——响应体里
    明明白白是成功的内容，日志却说失败。

    这是假阴性，比假阳性更贵：它会把人送去排查一个根本不存在的问题，
    而真正该被注意的东西（比如实例没扫码）淹在这条噪声底下。

    `_SUCCESS_STATUSES` 把这件事收成一个常量，别再逐个函数写 200/201。
    """

    def test_both_200_and_201_count_as_success(self):
        from connector.adapters.whatsapp.evolution_adapter import _SUCCESS_STATUSES

        assert 200 in _SUCCESS_STATUSES
        assert 201 in _SUCCESS_STATUSES

    def test_client_and_server_errors_do_not(self):
        from connector.adapters.whatsapp.evolution_adapter import _SUCCESS_STATUSES

        for bad in (400, 401, 403, 404, 409, 500, 502):
            assert bad not in _SUCCESS_STATUSES

    def test_no_bare_200_only_checks_remain(self):
        """结构钉：再有人写 `resp.status == 200` 就会红。"""
        from pathlib import Path

        src = Path("src/connector/adapters/whatsapp/evolution_adapter.py").read_text()
        assert (
            "resp.status == 200" not in src
        ), "还有只认 200 的检查——v2 的写操作返回 201，会被误判成失败"
