import sys

sys.path.append(".")
import json
import os

from util.log_util import get_logger

logger = get_logger(__name__)

from bson import ObjectId

from agent.prompt.character.coke_prompt import COKE_SYSTEM_PROMPT
from dao.user_dao import UserDAO
from util.embedding_util import upsert_one

if __name__ == "__main__":
    characters = [
        {
            "is_character": True,
            "name": "coke",
            "platforms": {
                "wechat": {
                    "id": os.getenv("CHARACTER_WXID_COKE", ""),
                    "account": os.getenv("CHARACTER_WXID_COKE", ""),
                    "nickname": "Coke",
                },
            },
            "status": "normal",
            "user_info": {
                "description": COKE_SYSTEM_PROMPT,
                "status": {
                    "place": "工位",
                    "action": "督促中",
                },
            },
        }
    ]

    user_dao = UserDAO()

    for character in characters:
        char_id = user_dao.upsert_user({"name": character["name"]}, character)
        print(char_id)
        char_result = user_dao.find_characters({"_id": ObjectId(char_id)})
        print(char_result[0])

        path = character["name"] + "/role/" + character["name"] + "/"
        files = os.listdir(path)
        for file in files:
            abs_file_name = path + file
            if "role_settings" in str(abs_file_name):
                print(abs_file_name)

                embeddings_kv = []
                with open(abs_file_name) as f:
                    embeddings_kv = f.readlines()

                for embedding_kv in embeddings_kv:
                    embeddings_kv_split = embedding_kv.split("：")
                    if len(embeddings_kv_split) != 2:
                        continue
                    print(embedding_kv)

                    key = embeddings_kv_split[0]
                    value = embeddings_kv_split[1]

                    eid = upsert_one(
                        key,
                        value,
                        metadata={
                            "type": "character_global",
                            "uid": None,
                            "cid": char_id,
                            "url": None,
                            "file": None,
                        },
                    )

                    print(eid)

        with open("agent/role/" + character["name"] + "/role_image.jsonl", "r") as f:
            images = f.readlines()

        for image in images:
            image_json = json.loads(image)
            print(image_json)

            key = image_json["character_global_key"]
            value = (
                "【照片故事】"
                + image_json["Extension"]
                + "【照片描述】"
                + image_json["Description"]
            )

            eid = upsert_one(
                key,
                value,
                metadata={
                    "type": "character_photo",
                    "uid": None,
                    "cid": char_id,
                    "url": image_json["origin_path"],
                    "file": image_json["saved_path"],
                },
            )

            print(eid)
