# -*- coding: utf-8 -*-
"""渠道装配：配置 → 适配器。

改动前 agent_runner.run_webhook_server 里那段内联的 save_whatsapp_message
调的是 `user_dao.find_user_by_platform_id` / `find_character_by_platform_id`
—— UserDAO 上**这两个方法都不存在**（真名是 get_user_by_platform /
find_by_platform）。因为 enabled 一直是 false，这段代码从没被执行过，
第一条真实消息进来就是 AttributeError。这里的钉子是那条修好的路。
"""

import pytest

from connector.whatsapp.whatsapp_channel import build_adapter

pytestmark = pytest.mark.unit


def _config(**overrides):
    base = {
        "enabled": True,
        "api_type": "evolution",
        "evolution": {
            "api_base": "http://localhost:8082",
            "api_key": "secret",
            "instance_name": "coke",
            "webhook_url": "http://1.2.3.4:8081/webhook/whatsapp",
        },
        "webhook": {"host": "0.0.0.0", "port": 8081, "path": "/webhook/whatsapp"},
    }
    base.update(overrides)
    return base


class TestBuildAdapter:
    def test_disabled_config_builds_nothing(self):
        assert build_adapter(_config(enabled=False)) is None

    def test_missing_enabled_key_builds_nothing(self):
        assert build_adapter({}) is None

    def test_evolution_is_the_default_api_type(self):
        adapter = build_adapter(_config())
        assert adapter.channel_id == "whatsapp"
        assert "Evolution" in adapter.display_name

    def test_evolution_config_reaches_the_endpoints(self):
        adapter = build_adapter(_config())
        assert (
            adapter.send_text_endpoint()
            == "http://localhost:8082/message/sendText/coke"
        )

    def test_webhook_path_is_honored(self):
        adapter = build_adapter(_config(webhook={"port": 8081, "path": "/hooks/wa"}))
        assert adapter.webhook_path == "/hooks/wa"

    def test_cloud_api_type_builds_the_meta_adapter(self):
        adapter = build_adapter(
            _config(
                api_type="cloud_api",
                cloud_api={
                    "phone_number_id": "123",
                    "access_token": "t",
                    "verify_token": "v",
                    "app_secret": "s",
                },
            )
        )
        assert adapter.channel_id == "whatsapp"
        assert "Evolution" not in adapter.display_name


class TestIngestorWiring:
    def test_dao_methods_the_ingestor_calls_actually_exist(self):
        from dao.user_dao import UserDAO

        for name in ("find_characters", "find_users", "create_user"):
            assert hasattr(UserDAO, name), f"UserDAO 缺少 {name}"

    def test_the_old_broken_method_names_are_gone_from_the_runner(self):
        from pathlib import Path

        source = Path("src/agent/runner/agent_runner.py").read_text()
        assert "find_user_by_platform_id(" not in source
        assert "find_character_by_platform_id(" not in source


class TestFailureIsolation:
    @pytest.mark.asyncio
    async def test_a_broken_whatsapp_channel_does_not_kill_the_process(
        self, monkeypatch
    ):
        """agent_runner.main() 用的是 `asyncio.gather(*workers)`——**不带**
        return_exceptions。任何一个 worker 抛异常都会一路穿上去，
        `asyncio.run(main())` 退出，**把线上跑着的微信 worker 一起带走**。

        WhatsApp 这边最现实的触发点是 `server.start()` 绑 8081 端口失败
        （端口被占、权限不足）。新加一个渠道不该有能力弄死整个服务。
        """
        import asyncio

        from unittest.mock import AsyncMock, Mock

        import connector.adapters.whatsapp.webhook_server as ws
        from connector.whatsapp import whatsapp_channel as wc

        adapter = Mock()
        adapter.stop = AsyncMock()
        server = Mock()
        server.start = AsyncMock(side_effect=OSError("address already in use"))
        server_factory = Mock(return_value=server)
        monkeypatch.setattr(ws, "WebhookServer", server_factory)
        monkeypatch.setattr(wc, "build_adapter", lambda config: adapter)
        monkeypatch.setattr(wc, "build_ingestor", lambda adapter: Mock())

        failure_handled = asyncio.Event()
        log_error = Mock(side_effect=lambda message: failure_handled.set())
        monkeypatch.setattr(wc.logger, "error", log_error)
        task = asyncio.create_task(wc.run_whatsapp_channel({"whatsapp": _config()}))
        observed = asyncio.create_task(failure_handled.wait())
        try:
            done, _ = await asyncio.wait(
                [task, observed], timeout=1.0, return_when=asyncio.FIRST_COMPLETED
            )
            assert observed in done, "没有观察到启动故障被隔离"
            assert not task.done(), "渠道异常向外传播，会带走其他 worker"
            server.start.assert_awaited_once()
            adapter.stop.assert_awaited_once()
            assert "address already in use" in log_error.call_args.args[0]
        finally:
            task.cancel()
            observed.cancel()
            await asyncio.gather(task, observed, return_exceptions=True)


class TestAdapterIsStartedExactlyOnce:
    @pytest.mark.asyncio
    async def test_channel_does_not_double_start_the_adapter(self):
        """`WebhookServer.start()` 自己会遍历已注册适配器逐个 start
        （webhook_server.py:201）。渠道装配这边再调一次，adapter.start()
        就跑两遍——每遍新建一个 aiohttp.ClientSession，第一个直接泄漏：

            ERROR-asyncio-Unclosed client session

        部署日志里"Evolution API 适配器已启动"打了两次就是这个。
        """
        import asyncio

        from connector.whatsapp import whatsapp_channel as wc

        starts = []

        class FakeAdapter:
            channel_id = "whatsapp"
            display_name = "fake"
            webhook_path = "/webhook/whatsapp"
            is_running = True

            def on_message(self, handler):
                pass

            async def start(self):
                starts.append(1)

            async def stop(self):
                pass

        adapter = FakeAdapter()
        monkey_server = []

        class FakeServer:
            def __init__(self, host=None, port=None):
                self.is_running = True
                monkey_server.append(self)

            def register_adapter(self, a):
                self.adapter = a

            async def start(self):
                await self.adapter.start()

            async def stop(self):
                self.is_running = False

        import connector.adapters.whatsapp.webhook_server as ws

        orig_server, orig_build_adapter, orig_build_ingestor = (
            ws.WebhookServer,
            wc.build_adapter,
            wc.build_ingestor,
        )
        ws.WebhookServer = FakeServer
        wc.build_adapter = lambda cfg: adapter

        class FakeIngestor:
            async def ingest(self, m):
                pass

        wc.build_ingestor = lambda a: FakeIngestor()
        try:
            task = asyncio.create_task(
                wc.run_whatsapp_channel({"whatsapp": {"enabled": True}})
            )
            await asyncio.sleep(0.2)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        finally:
            ws.WebhookServer, wc.build_adapter, wc.build_ingestor = (
                orig_server,
                orig_build_adapter,
                orig_build_ingestor,
            )

        assert starts == [1], f"adapter.start() 跑了 {len(starts)} 次，应该 1 次"
