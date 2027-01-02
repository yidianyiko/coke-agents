# -*- coding: utf-8 -*-
"""WhatsApp 出口：outputmessages → Evolution API。

改动前这条路**根本不存在**：`ecloud_output.py:41` 把查询写死成
`{"platform": "wechat"}`，而 agent 出口是按会话平台打标的
（`agent/utils/message_util.py:291`）——所以 WhatsApp 的回复会被正确地
写进库、然后永远 pending 躺在那里，一行报错都不会有。

这个 worker 就是对称的另一半，形状照抄 ecloud_output.output_handler。
"""

import asyncio
import time
import traceback
from typing import Any, Callable, Dict, Optional

from connector.whatsapp.whatsapp_message import outputmessage_to_send_params
from util.log_util import get_logger

logger = get_logger(__name__)


class WhatsAppOutputWorker:
    """轮询 outputmessages，把 whatsapp 那一份发出去。"""

    def __init__(
        self,
        adapter,
        mongo=None,
        user_dao=None,
        save: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ):
        if mongo is None:
            from dao.mongo import MongoDBBase

            mongo = MongoDBBase()
        if user_dao is None:
            from dao.user_dao import UserDAO

            user_dao = UserDAO()
        if save is None:
            from entity.message import save_outputmessage

            save = save_outputmessage

        self.adapter = adapter
        self.mongo = mongo
        self.user_dao = user_dao
        self.save = save

    async def run_forever(self):
        while True:
            await asyncio.sleep(1)
            try:
                await self.handle_once()
            except Exception:
                logger.error(traceback.format_exc())

    async def handle_once(self) -> None:
        message = await asyncio.to_thread(self._claim_one)
        if message is None:
            return

        try:
            user = await asyncio.to_thread(
                self.user_dao.get_user_by_id, message["to_user"]
            )
            if user is None:
                raise ValueError(f"user not found: {message['to_user']}")

            params = outputmessage_to_send_params(message, user)
            ok = await self._send(params)
            if not ok:
                raise RuntimeError("Evolution API 返回发送失败")

            await self._finish(message, "handled")
        except Exception:
            logger.error(traceback.format_exc())
            await self._finish(message, "failed")


    def _claim_one(self) -> Optional[Dict[str, Any]]:
        return self.mongo.find_one(
            "outputmessages",
            {
                "platform": "whatsapp",
                "status": "pending",
                "expect_output_timestamp": {"$lte": int(time.time())},
            },
        )

    async def _send(self, params: Dict[str, Any]) -> bool:
        if params["message_type"] == "voice":
            return await self.adapter.send_audio(params["number"], params["media_url"])
        if params["message_type"] == "image":
            media_url = params.get("media_url")
            if not media_url:
                raise ValueError("image outputmessage 缺少 metadata.url")
            return await self.adapter.send_media(
                params["number"], "image", params.get("caption") or "", media_url
            )
        return await self.adapter.send_text(params["number"], params["text"])

    async def _finish(self, message: Dict[str, Any], status: str) -> None:
        message["status"] = status
        message["handled_timestamp"] = int(time.time())
        await asyncio.to_thread(self.save, message)
        try:
            from agent.runner.reminder_settlement import (
                settle_reminders_for_outputmessage,
            )

            receipt = "accepted" if status in ("handled", "accepted") else "failed"
            await asyncio.to_thread(
                settle_reminders_for_outputmessage,
                message.get("_id"),
                receipt,
            )
        except Exception:
            logger.error(traceback.format_exc())


async def run_whatsapp_output(adapter):
    """给 agent_runner 用的入口。"""
    await WhatsAppOutputWorker(adapter).run_forever()
