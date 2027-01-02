# -*- coding: utf-8 -*-
import sys

sys.path.append(".")
import time

from util.log_util import get_logger

logger = get_logger(__name__)

from dao.mongo import MongoDBBase
from dao.user_dao import UserDAO
from entity.message import save_outputmessage

from_user = "6916d8f79c455f8b8d06ecec"
to_user = "6916f48dd16895f164265eea"


mongo = MongoDBBase()
user_dao = UserDAO()
user = user_dao.get_user_by_id(from_user)
user_name = user["platforms"]["wechat"]["nickname"]

while True:
    time.sleep(1)
    now = int(time.time())
    message = mongo.find_one(
        "outputmessages",
        {
            "platform": "wechat",
            "from_user": from_user,
            "to_user": to_user,
            "status": "pending",
            "expect_output_timestamp": {"$lt": now},
        },
    )

    if message is None:
        continue

    now = int(time.time())
    print(user_name + "：" + message["message"])
    print()

    message["status"] = "handled"
    message["handled_timestamp"] = now

    save_outputmessage(message)
