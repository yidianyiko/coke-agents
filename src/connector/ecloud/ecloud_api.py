# -*- coding: utf-8 -*-
import json
import os
import sys

import requests

sys.path.append(".")

from util.log_util import get_logger

logger = get_logger(__name__)

from conf.config import CONF

auth = CONF["ecloud"]["Authorization"]
_configured_host = str(CONF.get("ecloud", {}).get("host") or "")
if _configured_host.startswith("${"):
    _configured_host = ""
host = (os.getenv("ECLOUD_API_BASE") or _configured_host).rstrip("/")


class EcloudApi:
    @staticmethod
    def get_contact(wc_id, target_user_alias):
        wid = CONF["ecloud"]["wId"][target_user_alias]
        data = {"wId": wid, "wcId": wc_id}
        logger.info(data)
        resp = requests.post(
            url=host + "/getContact",
            json=data,
            headers={"Authorization": auth, "Content-Type": "application/json"},
        )

        resp_json = json.loads(resp.content.decode("utf-8"))
        return resp_json

    @staticmethod
    def send_text(data):
        resp = requests.post(
            url=host + "/sendText",
            json=data,
            headers={"Authorization": auth, "Content-Type": "application/json"},
        )

        resp_json = json.loads(resp.content.decode("utf-8"))
        return resp_json

    @staticmethod
    def send_voice(data):
        resp = requests.post(
            url=host + "/sendVoice",
            json=data,
            headers={"Authorization": auth, "Content-Type": "application/json"},
        )

        resp_json = json.loads(resp.content.decode("utf-8"))
        return resp_json

    @staticmethod
    def send_image(data):
        resp = requests.post(
            url=host + "/sendImage2",
            json=data,
            headers={"Authorization": auth, "Content-Type": "application/json"},
        )

        resp_json = json.loads(resp.content.decode("utf-8"))
        return resp_json

    @staticmethod
    def get_message_voice(data):
        resp = requests.post(
            url=host + "/getMsgVoice",
            json=data,
            headers={"Authorization": auth, "Content-Type": "application/json"},
        )

        resp_json = json.loads(resp.content.decode("utf-8"))
        return resp_json

    @staticmethod
    def get_message_image(data):
        resp = requests.post(
            url=host + "/getMsgImg",
            json=data,
            headers={"Authorization": auth, "Content-Type": "application/json"},
        )

        resp_json = json.loads(resp.content.decode("utf-8"))
        return resp_json

    @staticmethod
    def send_moments_image(data):
        resp = requests.post(
            url=host + "/snsSendImage",
            json=data,
            headers={"Authorization": auth, "Content-Type": "application/json"},
        )

        resp_json = json.loads(resp.content.decode("utf-8"))
        return resp_json


if __name__ == "__main__":
    target_user_alias = os.getenv("ECLOUD_DEMO_WID_ALIAS", "")
    wc_id = os.getenv("ECLOUD_DEMO_WCID", "")
    voice_url = os.getenv("ECLOUD_DEMO_VOICE_URL", "")
    if not (target_user_alias and wc_id and voice_url):
        raise SystemExit(
            "ECLOUD_DEMO_WID_ALIAS/ECLOUD_DEMO_WCID/ECLOUD_DEMO_VOICE_URL are not configured"
        )
    data = {
        "wId": CONF["ecloud"]["wId"][target_user_alias],
        "wcId": wc_id,
        "content": voice_url,
        "length": 24,
    }
    resp_json = EcloudApi.send_voice(data)
    print(resp_json)
