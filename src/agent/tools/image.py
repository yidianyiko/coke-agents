import sys

sys.path.append(".")
import os
import time

from util.log_util import get_logger

logger = get_logger(__name__)

from urllib.parse import urlparse

import requests

from framework.tool.text2image.liblib import get_generation_status, text2img
from util.oss import bucket, upload_file


def generate_character_image(
    prompt, img_count=1, mode=0, sub_mode="半身照", resized_width=768, resized_height=1024
):
    char_lora_info = "bursty breasts, miluo_zg,"
    char_head = "(only one Asian girl),age 26, long black hair,straight hairstyle,elegant oval face,porcelain white skin,sharp phoenix eyes,thin arched eyebrows,high nose bridge,small cherry lips,defined jawline,subtle gray eyeshadow,nice fingers, nice hands,"


    char_breasts = ","
    char_lower = ","

    additional_network = []
    if mode == 0:
        checkpoint_id = "104c076149f14a3a8f0ac148ce780e87"
        prompt = char_lora_info + prompt
        prompt = char_head + prompt
        additional_network = [
            {
                "modelId": "b9171e4a85e44d61a56de4a16e820879",
                "weight": 0.4,
            },
            {
                "modelId": "37226fda3dbc4285b75e0e414adae592",
                "weight": 0.8,
            },
            {
                "modelId": "8d01e6b9ba734126a945c11749fd8506",
                "weight": 0.55,
            },
            {
                "modelId": "d66f79440e854f94b6b3f64e44a32e0a",
                "weight": 0.2,
            },
        ]
    else:
        checkpoint_id = "412b427ddb674b4dbab9e5abd5ae6057"
        additional_network = []

    if sub_mode in ["全身照", "半身照"]:
        prompt = char_breasts + prompt

    if sub_mode in ["全身照"]:
        prompt = char_lower + prompt

    prompt = "no logo," + prompt

    generate_params = {
        "checkPointId": checkpoint_id,
        "prompt": prompt,
        "negativePrompt": "ng_deepnegative_v1_75t,(badhandv4:1.2),EasyNegative,(worst quality:2),",
        "clipSkip": 2,
        "sampler": 1,
        "steps": 25,
        "cfgScale": 3.5,
        "randnSource": 0,
        "seed": -1,
        "imgCount": img_count,
        "restoreFaces": 0,
        "resizeMode": 0,
        "width": resized_width,
        "height": resized_height,
        "additionalNetwork": additional_network,
    }

    resp_json = text2img(generate_params)
    logger.info(resp_json)

    generate_uuid = resp_json["data"]["generateUuid"]
    return generate_uuid


def generate_character_image_save(
    generate_uuid, save_path="agent/role/default/role_image/"
):
    for i in range(60):
        time.sleep(5)
        status_json = get_generation_status(generate_uuid)
        logger.info(status_json)

        if status_json["data"]["generateStatus"] >= 5:
            saved_paths = []
            origin_paths = []
            for image in status_json["data"]["images"]:
                file_name = str(image["imageUrl"]).split("/")[-1]
                saved_path = download_image(image["imageUrl"], save_path, file_name)
                origin_paths.append(image["imageUrl"])
                saved_paths.append(saved_path)
            return origin_paths, saved_paths


def download_image(url, save_path=None, filename=None, timeout=10):
    """
    下载公网图片到本地（支持自定义文件名）
    :param url: 图片公网地址（需带http/https）
    :param save_path: 保存路径（可以是完整路径或目录路径）
    :param filename: 自定义文件名（带扩展名）
    :param timeout: 请求超时时间（秒）
    :return: 文件保存路径
    """
    try:
        response = requests.get(
            url, stream=True, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"}
        )
        response.raise_for_status()

        if filename:
            if save_path:
                save_dir = os.path.dirname(save_path)
                if not os.path.basename(save_path):
                    save_dir = save_path.rstrip(os.sep)
            else:
                save_dir = os.getcwd()

            save_path = os.path.join(save_dir, filename)
        elif not save_path:
            path = urlparse(url).path
            auto_name = os.path.basename(path) or "downloaded_image.jpg"
            save_path = os.path.join(os.getcwd(), auto_name)

        save_dir = os.path.dirname(save_path)
        if save_dir and not os.path.exists(save_dir):
            os.makedirs(save_dir, exist_ok=True)

        with open(save_path, "wb") as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)

        logger.info(f"文件已保存至：{os.path.abspath(save_path)}")
        return save_path

    except Exception as e:
        logger.info(f"下载失败：{str(e)}")
        return None


def upload_image(photo_id):
    from dao.mongo import MongoDBBase

    mongo = MongoDBBase()

    photo = mongo.get_vector_by_id("embeddings", photo_id)
    if photo is None:
        return None

    local_path = photo["metadata"]["file"]
    with open(local_path, "rb") as f:
        data = f.read()
    file_name = local_path.split("/")[-1]
    upload_file(bucket, file_name, data)

    url = bucket.sign_url("GET", file_name, 60 * 60)

    return url


if __name__ == "__main__":
    prompt = """one girl"""

    task_id = generate_character_image(prompt, 1, 0, "全身照")
    saved = generate_character_image_save(task_id)
    print(saved)
