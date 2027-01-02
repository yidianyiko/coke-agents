# -*- coding: utf-8 -*-
"""WhatsApp 渠道装配：把协议适配器、入口、出口接成一条完整的路。

一条 WhatsApp 消息的完整往返：

    Evolution API ──webhook──▶ WebhookServer ──▶ EvolutionAdapter.to_standard
                                                        │
                                          WhatsAppIngestor.ingest
                                                        ▼
                                                 inputmessages
                                                        │
                                    MessageAcquirer（已经是多平台的）
                                                        ▼
                                          三阶段 workflow → outputmessages
                                                        │
                                    WhatsAppOutputWorker.handle_once
                                                        ▼
                                     Evolution API ──▶ 用户手机
"""

import asyncio
import traceback
from typing import Any, Dict, Optional

from util.log_util import get_logger

logger = get_logger(__name__)


def build_adapter(whatsapp_config: Dict[str, Any]):
    """按 api_type 造协议适配器。配置没开就返回 None。"""
    if not whatsapp_config.get("enabled", False):
        return None

    webhook_config = whatsapp_config.get("webhook", {}) or {}
    webhook_path = webhook_config.get("path", "/webhook/whatsapp")
    api_type = whatsapp_config.get("api_type", "evolution")

    if api_type == "evolution":
        from connector.adapters.whatsapp.evolution_adapter import EvolutionAdapter

        evolution = whatsapp_config.get("evolution", {}) or {}
        return EvolutionAdapter(
            api_base=evolution.get("api_base", "http://localhost:8080"),
            api_key=evolution.get("api_key", ""),
            instance_name=evolution.get("instance_name", "coke"),
            webhook_url=evolution.get(
                "webhook_url", "http://localhost:8081/webhook/whatsapp"
            ),
            webhook_path=webhook_path,
        )

    from connector.adapters.whatsapp.whatsapp_adapter import WhatsAppAdapter

    cloud = whatsapp_config.get("cloud_api", {}) or {}
    return WhatsAppAdapter(
        phone_number_id=cloud.get("phone_number_id"),
        access_token=cloud.get("access_token"),
        verify_token=cloud.get("verify_token"),
        app_secret=cloud.get("app_secret"),
        webhook_path=webhook_path,
    )


def build_ingestor(adapter):
    """入口。图片/语音的处理器始终挂上——模型或 ffmpeg 不可用时它们会
    自己降级成 "[图片识别失败]" / "[语音识别失败]"（和微信那条路同一约定），
    而不是把消息整条丢掉。"""
    from connector.whatsapp.whatsapp_image import EvolutionImageDescriber
    from connector.whatsapp.whatsapp_input import WhatsAppIngestor
    from connector.whatsapp.whatsapp_voice import EvolutionVoiceTranscriber

    return WhatsAppIngestor(
        image_describer=EvolutionImageDescriber(adapter),
        voice_transcriber=EvolutionVoiceTranscriber(adapter),
    )


async def run_whatsapp_channel(config: Dict[str, Any]) -> None:
    """起 WhatsApp 渠道，并且**保证它炸不死别人**。

    `agent_runner.main()` 用的是 `asyncio.gather(*workers)`——不带
    return_exceptions。任何一个 worker 抛异常都会一路穿到
    `asyncio.run(main())`，进程退出，**把线上正在跑的微信 worker 一起带走**。

    最现实的触发点是 `server.start()` 绑 8081 失败（端口被占、权限不足）。
    新加一个渠道不该有能力弄死整个服务：这里把异常收住，大声记日志，然后
    停在原地当一个哑 task。
    """
    try:
        await _run_whatsapp_channel(config)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.error(
            "WhatsApp 渠道启动失败，该渠道停用；其他平台不受影响：\n"
            + traceback.format_exc()
        )
        while True:
            await asyncio.sleep(3600)


async def _run_whatsapp_channel(config: Dict[str, Any]) -> None:
    whatsapp_config = config.get("whatsapp", {}) or {}
    adapter = build_adapter(whatsapp_config)
    if adapter is None:
        logger.debug("WhatsApp 未启用，跳过")
        while True:
            await asyncio.sleep(3600)

    from connector.adapters.whatsapp.webhook_server import WebhookServer
    from connector.whatsapp.whatsapp_output import WhatsAppOutputWorker

    logger.info(f"WhatsApp 渠道启动: {adapter.display_name}")

    webhook_config = whatsapp_config.get("webhook", {}) or {}
    server = WebhookServer(
        host=webhook_config.get("host", "0.0.0.0"),
        port=webhook_config.get("port", 8081),
    )

    ingestor = build_ingestor(adapter)
    adapter.on_message(ingestor.ingest)
    server.register_adapter(adapter)

    try:
        await server.start()
    except Exception:
        await adapter.stop()
        raise

    output_task = asyncio.create_task(WhatsAppOutputWorker(adapter).run_forever())
    logger.info("WhatsApp 出口 worker 已启动")

    try:
        while server.is_running:
            await asyncio.sleep(1)
    except asyncio.CancelledError:
        logger.info("WhatsApp 渠道停止中...")
        raise
    finally:
        output_task.cancel()
        await adapter.stop()
        await server.stop()
