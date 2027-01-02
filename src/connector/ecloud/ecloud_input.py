import logging
import sys
import time

import requests
from flask import Flask, jsonify, request

sys.path.append(".")
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s-%(name)s-%(levelname)s-%(message)s"
)
logger = logging.getLogger(__name__)

app = Flask(__name__)

from conf.config import CONF
from connector.ecloud.ecloud_adapter import (
    ecloud_message_to_std,
    is_group_message,
    should_respond_to_group_message,
)
from connector.ecloud.ecloud_api import EcloudApi
from dao.mongo import MongoDBBase
from dao.user_dao import UserDAO
from util.redis_client import RedisClient
from util.redis_stream import publish_input_event

try:
    import redis  # type: ignore
except ImportError:  # pragma: no cover - optional dependency until redis is installed
    redis = None

mongo = MongoDBBase()
user_dao = UserDAO()
redis_conf = RedisClient.from_config()
redis_client = (
    redis.Redis(host=redis_conf.host, port=redis_conf.port, db=redis_conf.db)
    if redis is not None
    else None
)


def _publish_stream_event(message_id: str, platform: str, ts: int) -> None:
    if redis_client is None:
        return
    publish_input_event(
        redis_client,
        message_id,
        platform,
        ts,
        stream_key=redis_conf.stream_key,
    )


whitelist = CONF.get("ecloud", {}).get("forward_whitelist") or {}

user_whitelist = []

supported_message_types = [
    "60001",
    "60014",
    "60004",
    "60002",
    "80001",
    "80014",
    "80004",
    "80002",
]


@app.route("/message", methods=["POST"])
def handle_message():
    """
    Handle incoming message requests and forward them based on wcId
    """
    if not request.is_json:
        logger.warning("Request is not JSON")
        return jsonify({"status": "error", "message": "Request must be JSON"}), 400

    data = request.get_json()
    logger.info(data)

    wc_id = data.get("wcId")

    if not wc_id:
        logger.warning("No wcId in request")
        return jsonify({"status": "error", "message": "No wcId provided"}), 400

    if wc_id in whitelist:
        forward_url = whitelist[wc_id]

        try:
            logger.info(f"Forwarding request for wcId {wc_id} to {forward_url}")
            response = requests.post(
                forward_url, json=data, headers={"Content-Type": "application/json"}
            )

            return jsonify(
                {
                    "status": "success",
                    "message": f"Request forwarded to {forward_url}",
                    "forward_status": response.status_code,
                    "forward_response": (
                        response.json()
                        if response.headers.get("content-type") == "application/json"
                        else response.text
                    ),
                }
            )

        except requests.RequestException as e:
            logger.error(f"Error forwarding request: {str(e)}")
            return (
                jsonify(
                    {
                        "status": "error",
                        "message": f"Error forwarding request: {str(e)}",
                    }
                ),
                500,
            )
    else:
        logger.info("message incoming, handling...")

        if data["messageType"] not in supported_message_types:
            logger.info("not supported message type.")
            return (
                jsonify(
                    {"status": "success", "message": "not supported message type."}
                ),
                200,
            )

        if len(user_whitelist) != 0:
            if data["data"]["fromUser"] not in user_whitelist:
                logger.info("user not in white list, ignore this message")
                return (
                    jsonify(
                        {
                            "status": "success",
                            "message": "user not in white list, ignore this message",
                        }
                    ),
                    200,
                )

        characters = user_dao.find_characters(
            {"platforms.wechat.id": data["data"]["toUser"]}
        )

        if len(characters) == 0:
            return (
                jsonify(
                    {"status": "success", "message": "character not exist, skip..."}
                ),
                200,
            )

        cid = str(characters[0]["_id"])
        character = characters[0]

        if is_group_message(data):
            group_config = CONF.get("ecloud", {}).get("group_chat", {})
            bot_wxid = data["data"]["toUser"]
            bot_nickname = character.get("name", "")

            if not should_respond_to_group_message(
                data, group_config, bot_wxid, bot_nickname
            ):
                logger.info("group message filtered by reply policy")
                return (
                    jsonify(
                        {
                            "status": "success",
                            "message": "group message filtered by reply policy",
                        }
                    ),
                    200,
                )

        users = user_dao.find_users({"platforms.wechat.id": data["data"]["fromUser"]})

        if len(users) == 0:
            logger.info("user not exist, create a new one")
            target_user_alias = characters[0]["name"]

            try:
                resp_json = EcloudApi.get_contact(
                    data["data"]["fromUser"], target_user_alias
                )
                logger.info(resp_json)

                if not resp_json or resp_json.get("code") != "1000":
                    logger.error(
                        f"getContact API failed: {resp_json.get('message', 'unknown error')}"
                    )
                    return (
                        jsonify(
                            {
                                "status": "error",
                                "message": "failed to get user contact info",
                            }
                        ),
                        500,
                    )

                contact_data = resp_json.get("data", [])
                if not contact_data:
                    logger.error("getContact returned empty data array")
                    return (
                        jsonify(
                            {
                                "status": "error",
                                "message": "user contact info not found",
                            }
                        ),
                        500,
                    )

                user_wechat_info = contact_data[0]
            except Exception as e:
                logger.error(f"getContact exception: {str(e)}")
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": f"failed to get user contact: {str(e)}",
                        }
                    ),
                    500,
                )

            uid = user_dao.create_user(
                {
                    "is_character": False,
                    "name": user_wechat_info.get("userName", data["data"]["fromUser"]),
                    "platforms": {
                        "wechat": {
                            "id": data["data"]["fromUser"],
                            "account": user_wechat_info.get(
                                "userName", data["data"]["fromUser"]
                            ),
                            "nickname": user_wechat_info.get("nickName", ""),
                        },
                    },
                    "status": "normal",
                    "user_info": {},
                    "user_wechat_info": user_wechat_info,
                }
            )
        else:
            uid = str(users[0]["_id"])

        std = ecloud_message_to_std(data)
        std["from_user"] = uid
        std["to_user"] = cid

        new_msg_id = std.get("metadata", {}).get("new_msg_id")
        if new_msg_id:
            existing = mongo.find_one(
                "inputmessages", {"metadata.new_msg_id": new_msg_id}
            )
            if existing:
                logger.info(f"duplicate message detected, newMsgId={new_msg_id}")
                return (
                    jsonify(
                        {"status": "success", "message": "duplicate message, skipped"}
                    ),
                    200,
                )

        inserted_id = mongo.insert_one("inputmessages", std)
        _publish_stream_event(
            inserted_id,
            std.get("platform", "wechat"),
            int(std.get("input_timestamp", time.time())),
        )

        return jsonify({"status": "success", "message": "message handing..."}), 200


if __name__ == "__main__":
    logger.info("Starting Flask forwarding service")
    app.run(host="0.0.0.0", port=8080, debug=False)
