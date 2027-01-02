# -*- coding: utf-8 -*-
"""
角色系统提示词模块

每个角色有一个独立的 prompt 文件，包含其系统提示词。
这样可以：
- 使用 Git 进行版本控制
- 方便进行 prompt 微调和迭代
- 与其他 prompt 文件保持一致的管理方式
"""

from agent.prompt.character.coke_prompt import COKE_SYSTEM_PROMPT

CHARACTER_PROMPTS = {"coke": COKE_SYSTEM_PROMPT}


def get_character_prompt(character_name: str) -> str | None:
    return CHARACTER_PROMPTS.get(character_name.lower())
