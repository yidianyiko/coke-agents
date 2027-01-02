import base64
import hmac
import sys
import time
import uuid
from hashlib import sha1

import requests

sys.path.append(".")

from conf.config import CONF
from util.str_util import remove_chinese

host = "https://openapi.liblibai.cloud"


def make_sign(uri="/api/generate/webui/text2img"):
    """
    生成签名
    """

    access_key = CONF["liblib"]["AccessKey"]
    secret_key = CONF["liblib"]["SecretKey"]

    timestamp = str(int(time.time() * 1000))
    signature_nonce = str(uuid.uuid4())
    content = "&".join((uri, timestamp, signature_nonce))

    digest = hmac.new(secret_key.encode(), content.encode(), sha1).digest()
    sign = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()

    uri_params = [
        "AccessKey=" + access_key,
        "Signature=" + sign,
        "Timestamp=" + timestamp,
        "SignatureNonce=" + signature_nonce,
    ]
    uri_param = "&".join(uri_params)

    return uri_param




def text2img(generate_params, template_uuid="6f7c4652458d4802969f8d089cf5b91"):
    uri = "/api/generate/webui/text2img"
    uri_param = make_sign(uri)

    resp = requests.post(
        url=host + uri + "?" + uri_param,
        headers={"Content-Type": "application/json"},
        json={"templateUuid": template_uuid, "generateParams": generate_params},
    )

    resp_json = resp.json()
    return resp_json


def get_generation_status(generate_uuid):
    uri = "/api/generate/webui/status"
    uri_param = make_sign(uri)

    resp = requests.post(
        url=host + uri + "?" + uri_param,
        headers={"Content-Type": "application/json"},
        json={"generateUuid": generate_uuid},
    )

    resp_json = resp.json()
    return resp_json


if __name__ == "__main__":

    def generate_one_luoyun(
        prompt,
        img_count=1,
        mode=0,
        sub_mode="半身照",
        resized_width=768,
        resized_height=1024,
    ):
        char_lora_info = "bursty breasts, FRESHIDEAS Perfect lady's fingers, miluo_zg,"
        char_head = "(only one Asian girl),age 24,brown hair,small wave hairstyle,long hair on shoulder,shawl hair,(porcelain-dewy skin, almond-shaped double eyelids, large eyes with slightly upturned outer corners, silky raven-black hair, short nose, short face, little round jaw, round chin, nude color lips),nice fingers, nice hands,"

        char_breasts = "(super huge breasts under clothes:1.4), "
        char_lower = "thin waist, a little fat butt,"

        if mode == 0:
            checkpoint_id = "eb80645cc47a4a65940a105a7daf5632"
            prompt = char_lora_info + prompt
            prompt = char_head + prompt
            additional_network = (
                [
                    {
                        "modelId": "b9171e4a85e44d61a56de4a16e820879",
                        "weight": 0.4,
                    },
                    {
                        "modelId": "8ae3c0cdc36740a0953bd8e5cb5d8bcd",
                        "weight": 0.6,
                    },
                    {
                        "modelId": "8d01e6b9ba734126a945c11749fd8506",
                        "weight": 0.4,
                    },
                    {
                        "modelId": "d66f79440e854f94b6b3f64e44a32e0a",
                        "weight": 0.2,
                    },
                    {
                        "modelId": "f8cdb49d52644876a14bfd6109e4332",
                        "weight": 0.6,
                    },
                ],
            )
        else:
            checkpoint_id = "412b427ddb674b4dbab9e5abd5ae6057"
            additional_network = []

        if sub_mode in ["全身照", "半身照"]:
            prompt = char_breasts + prompt

        if sub_mode in ["全身照"]:
            prompt = char_lower + prompt

        prompt = "no logo," + prompt

        prompt = remove_chinese(prompt)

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
            "resizedWidth": resized_width,
            "resizedHeight": resized_height,
            "additionalNetwork": additional_network,
        }

        resp_json = text2img(generate_params)
        print(resp_json)

        generate_uuid = resp_json["data"]["generateUuid"]
        return generate_uuid

    prompt = """wearing a thin strap nightgown,action is casually standing in front of the mirror,scene is a hotel room,standing in front of a full-length mirror,slightly motion blurred due to insufficient shutter speed,composition is casual,angle is awkward,the image is not symmetrical or aesthetically pleasing,the quality has a sense of everydayness and roughness,conveys "plain and unremarkable.", nice fingers,nice body,nice hands,nice legs,no fused fingers,
(only one Asian girl),age 24,brown hair,small wave hairstyle,long hair on shoulder,shawl hair,(super huge breasts under upper clothes:1.4),(cleavage),
(full body shot, side shot, side face),
(Porcelain-dewy skin, almond-shaped double eyelids, large eyes with slightly upturned outer corners, silky raven-black hair, short nose, short face, little round jaw, round chin),no logo, no tatoo, """

    task_id = generate_one_luoyun(prompt, 2)
    print(task_id)

    for i in range(60):
        time.sleep(5)
        status_json = get_generation_status(task_id)
        print(status_json)

        if status_json["data"]["generateStatus"] >= 5:
            break
