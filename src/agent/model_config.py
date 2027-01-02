# -*- coding: utf-8 -*-
"""
DeepSeek 模型配置（单一事实来源）

背景：DeepSeek V4 于 2026-04-24 发布，deepseek-chat / deepseek-reasoner
进入三个月过渡期，已于 2026-07-24 到期下线；API 现只保留 deepseek-v4-pro
和 deepseek-v4-flash。2026-07-25 05:30 起全线请求 400 失败。

官方迁移映射：
    deepseek-chat     -> deepseek-v4-flash（非思考模式）
    deepseek-reasoner -> deepseek-v4-flash（思考模式）

本项目原用 deepseek-chat，因此对位替代为 v4-flash + 关闭思考。
新模型思考模式默认 enabled，若不关闭：
1. 推理 token 计入 max_tokens 预算，会挤占正文空间，可能重新触发
   历史上那个「输出被截断导致 JSON 解析失败」的问题；
2. 额外增加延迟和成本；
3. 思考模式下 temperature / top_p / presence_penalty / frequency_penalty
   会被静默忽略。

参考：https://api-docs.deepseek.com/guides/thinking_mode/
"""

import os
from typing import Any, Dict

DEEPSEEK_MODEL_ID: str = os.getenv("DEEPSEEK_MODEL", "deepseek-v4-flash")
DEEPSEEK_BASE_URL: str = os.getenv(
    "DEEPSEEK_BASE_URL", "https://api.deepseek.com"
).rstrip("/")


def deepseek_extra_body(base_url: str, *, thinking: bool) -> Dict[str, Any]:
    """Use the gateway's native switch while preserving DeepSeek defaults."""
    if "openrouter.ai" in base_url.lower():
        return {"reasoning": {"enabled": thinking}}
    return {"thinking": {"type": "enabled" if thinking else "disabled"}}


DEEPSEEK_EXTRA_BODY: Dict[str, Any] = deepseek_extra_body(
    DEEPSEEK_BASE_URL, thinking=False
)

DEEPSEEK_EXTRA_BODY_THINKING: Dict[str, Any] = deepseek_extra_body(
    DEEPSEEK_BASE_URL, thinking=True
)
