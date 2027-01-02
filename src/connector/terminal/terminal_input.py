# -*- coding: utf-8 -*-
import sys

sys.path.append(".")
import time

from util.log_util import get_logger

logger = get_logger(__name__)

from dao.mongo import MongoDBBase
from dao.user_dao import UserDAO
from util.redis_client import RedisClient
from util.redis_stream import publish_input_event

try:
    import redis  # type: ignore
except ImportError:  # pragma: no cover - optional dependency until redis is installed
    redis = None

from_user = "6916f48dd16895f164265eea"
to_user = "6916d8f79c455f8b8d06ecec"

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


user = user_dao.get_user_by_id(from_user)
user_name = user["platforms"]["wechat"]["nickname"]

while True:
    input_text = input(user_name + "：")
    now = int(time.time())
    message = {
        "input_timestamp": now,
        "handled_timestamp": now,
        "status": "pending",
        "from_user": from_user,
        "platform": "wechat",
        "chatroom_name": None,
        "to_user": to_user,
        "message_type": "text",
        "message": input_text,
        "metadata": {},
    }

    id = mongo.insert_one("inputmessages", message)
    _publish_stream_event(id, message.get("platform", "wechat"), now)
    print("sent.")
