import sys

sys.path.append(".")
import copy
import time
import traceback

from util.log_util import get_logger

logger = get_logger(__name__)
import asyncio

from dotenv import load_dotenv

load_dotenv()
from conf.config import CONF
from connector.ecloud.ecloud_adapter import std_to_ecloud_message
from connector.ecloud.ecloud_api import EcloudApi
from dao.mongo import MongoDBBase
from dao.user_dao import UserDAO
from entity.message import save_outputmessage


async def run_ecloud_output():
    while True:
        await asyncio.sleep(1)
        try:
            await output_handler()
        except Exception:
            logger.error(traceback.format_exc())


async def main():
    await asyncio.gather(run_ecloud_output())


async def output_handler():
    mongo = MongoDBBase()
    user_dao = UserDAO()
    message = None

    try:
        now = int(time.time())
        message = mongo.find_one(
            "outputmessages",
            {
                "platform": "wechat",
                "status": "pending",
                "expect_output_timestamp": {
                    "$lte": now
                },
            },
        )

        if message is None:
            return

        logger.info("sending...")
        logger.info("output id=%s status=%s", message.get("_id"), message.get("status"))

        target_user_id = message["from_user"]

        character = user_dao.get_user_by_id(target_user_id)
        if character is None:
            raise Exception("character not found: " + str(target_user_id))

        user = user_dao.get_user_by_id(message["to_user"])
        if user is None:
            raise Exception("character not found: " + str(target_user_id))

        target_user_alias = character["name"]
        wid_map = CONF.get("ecloud", {}).get("wId", {})
        wid = wid_map.get(target_user_alias)
        if wid is None:
            for _alias, _wid in wid_map.items():
                wid = _wid
                break
        if wid is None:
            raise Exception(
                "ecloud wId not configured for alias: " + str(target_user_alias)
            )

        ecloud = std_to_ecloud_message(message)
        ecloud["wId"] = wid
        if message["chatroom_name"] is None:
            wechat_info = user.get("platforms", {}).get("wechat", {})
            wcid = wechat_info.get("account") or wechat_info.get("id")
            if not wcid:
                raise Exception(f"user {message['to_user']} missing wechat account/id")
            ecloud["wcId"] = wcid
        else:
            ecloud["wcId"] = message["chatroom_name"]
            original_sender_wxid = message.get("metadata", {}).get(
                "original_sender_wxid"
            )
            if original_sender_wxid:
                ecloud["at"] = original_sender_wxid

        logger.info("sending ecloud message...")

        resp_json = {"code": 1001}
        if message["message_type"] in ["text"]:
            resp_json = EcloudApi.send_text(ecloud)
        if message["message_type"] in ["voice"]:
            resp_json = EcloudApi.send_voice(ecloud)
            if resp_json["code"] != "1000":
                logger.info("sending voice error, fall back to text")
                fallback_message = copy.deepcopy(message)
                fallback_message["message_type"] = "text"
                ecloud = std_to_ecloud_message(fallback_message)
                ecloud["wId"] = wid
                if message["chatroom_name"] is None:
                    wechat_info = user.get("platforms", {}).get("wechat", {})
                    wcid = wechat_info.get("account") or wechat_info.get("id")
                    if wcid:
                        ecloud["wcId"] = wcid
                else:
                    ecloud["wcId"] = message["chatroom_name"]
                    original_sender_wxid = message.get("metadata", {}).get(
                        "original_sender_wxid"
                    )
                    if original_sender_wxid:
                        ecloud["at"] = original_sender_wxid
                resp_json = EcloudApi.send_text(ecloud)
        if message["message_type"] in ["image"]:
            resp_json = EcloudApi.send_image(ecloud)

        resp_code = str(resp_json.get("code", ""))
        now = int(time.time())
        if resp_code == "1000":
            message["status"] = "accepted"
            receipt_state = "accepted"
        else:
            message["status"] = "failed"
            receipt_state = "failed"
            logger.warning("ecloud send rejected with code=%s id=%s", resp_code, message.get("_id"))
        message["delivery_receipt"] = {
            "state": receipt_state,
            "api_code": resp_code,
            "checked_at": now,
        }
        message["handled_timestamp"] = now
        save_outputmessage(message)
        try:
            from agent.runner.reminder_settlement import (
                settle_reminders_for_outputmessage,
            )

            settle_reminders_for_outputmessage(message.get("_id"), receipt_state)
        except Exception as settle_err:
            logger.warning("ecloud reminder settlement failed: %s", settle_err)

    except Exception:
        logger.error(traceback.format_exc())
        if message is not None:
            now = int(time.time())
            message["status"] = "failed"
            message["delivery_receipt"] = {
                "state": "failed",
                "checked_at": now,
            }
            message["handled_timestamp"] = now
            save_outputmessage(message)
            try:
                from agent.runner.reminder_settlement import (
                    settle_reminders_for_outputmessage,
                )

                settle_reminders_for_outputmessage(message.get("_id"), "failed")
            except Exception as settle_err:
                logger.warning("ecloud reminder settlement failed: %s", settle_err)


if __name__ == "__main__":
    asyncio.run(main())
