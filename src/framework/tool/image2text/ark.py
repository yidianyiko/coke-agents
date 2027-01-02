import base64
import os
import sys

sys.path.append(".")

from volcenginesdkarkruntime import Ark

DEFAULT_VISION_MODEL = "ep-20251219144126-djgrz"


def encode_image(image_path):
    with open(image_path, "rb") as image_file:
        return base64.b64encode(image_file.read()).decode("utf-8")


def ark_image2text(prompt, image_url=None, image_path=None, image_format="png"):
    if image_url is None:
        base64_image = encode_image(image_path)
        image_url = f"data:image/{image_format};base64,{base64_image}"

    api_key = (os.getenv("ARK_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("ARK_API_KEY is not configured")
    model = (os.getenv("COKE_VISION_MODEL") or DEFAULT_VISION_MODEL).strip()
    client = Ark(api_key=api_key)

    response = client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": image_url},
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ],
    )

    return response.choices[0].message.content


if __name__ == "__main__":
    image_url = os.getenv("ARK_DEMO_IMAGE_URL", "")
    if not image_url:
        raise SystemExit("ARK_DEMO_IMAGE_URL is not configured")

    print(ark_image2text("请详细描述图片中有什么", image_url))
