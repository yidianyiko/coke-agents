import os

from openai import OpenAI

client = OpenAI(
    api_key=os.getenv("DASHSCOPE_API_KEY"),
    base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
)


def aliyun_search(messages, model="qwq-plus", stream=True, extra_body=None):
    if extra_body is None:
        extra_body = {
            "enable_search": True,
            "search_options": {
                "forced_search": True,
                "enable_source": True,
                "search_strategy": "pro",
            },
        }

    completion = client.chat.completions.create(
        model=model,
        messages=messages,
        stream=stream,
        extra_body=extra_body,
    )

    result = ""
    for chunk in completion:
        content = chunk.choices[0].delta.content
        if content is not None:
            result = result + content

    return result
