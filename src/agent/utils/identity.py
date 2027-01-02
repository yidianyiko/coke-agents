# -*- coding: utf-8 -*-
"""跨平台的身份解析。

`context.py:485` 会给任何缺 `platforms.wechat` 的实体补一个
`{"id": "", "nickname": "用户"}` 的空壳，好让下游一堆 `.get("wechat")`
不至于 KeyError。代价是：非微信用户会拿到一个**看起来合法的假昵称**。

所以取昵称不能直接读某个固定平台，也不能相信第一个读到的值。
"""

from typing import Any, Dict

_PLACEHOLDER_NICKNAMES = frozenset({"", "用户", "角色", "未知"})


def platform_nickname(
    entity: Dict[str, Any],
    platform: str,
    default: str = "用户",
) -> str:
    """这个人在当前会话里该被怎么称呼。

    顺序：本平台昵称 → 任意平台的真实昵称 → 顶层 name → default。
    占位昵称（见 `_PLACEHOLDER_NICKNAMES`）一律跳过。
    """
    platforms = entity.get("platforms") or {}

    own = (platforms.get(platform) or {}).get("nickname")
    if _is_real(own):
        return own

    for _plat, info in platforms.items():
        candidate = (info or {}).get("nickname")
        if _is_real(candidate):
            return candidate

    name = entity.get("name")
    if _is_real(name):
        return name

    return default


def _is_real(value: Any) -> bool:
    return (
        bool(value) and isinstance(value, str) and value not in _PLACEHOLDER_NICKNAMES
    )
