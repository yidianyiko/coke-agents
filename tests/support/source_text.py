# -*- coding: utf-8 -*-
"""结构钉用的源码文本：**先剥掉注释和文档串，再匹配**。

Duoduo 03:5x 的突变实验：把真实调用换成一句提到函数名的注释，
`assert "…" in inspect.getsource(x)` **照样绿**——
**钉子在替注释背书，而注释不能声称代码没有的性质。**

强度排序（这个模块是第 2 档，不是第 1 档）：
```
1. 能写成行为断言的，别用文本      ← 最强（身份闸那枚已改成这个）
2. 必须文本的，剥注释后再匹配      ← 本模块
3. 缺席断言（assert X not in ...） ← 现状即可，错的方向是安全的
```
"""

import io
import tokenize
from typing import Any


def source_without_comments(target: Any) -> str:
    """返回**保留原始排版、只把注释与文档串挖空**的源码文本。

    早先的写法是"按 token 重新拼一遍"，结果空白和引号都被规整了，
    `'"tool_called": False'` 这种带原样排版的断言全部落空——
    **剥注释的工具不该顺手改写代码的样子**。所以改成按 token 的坐标
    把注释/文档串**原地挖空**，其余一个字符不动。

    target 可以是对象（走 inspect.getsource）或一段源码字符串。
    """
    import inspect

    source = target if isinstance(target, str) else inspect.getsource(target)
    lines = source.splitlines(keepends=True)
    offsets = []
    total = 0
    for line in lines:
        offsets.append(total)
        total += len(line)

    def _pos(row: int, col: int) -> int:
        return offsets[row - 1] + col if 1 <= row <= len(offsets) else total

    holes = []
    previous_type = tokenize.INDENT
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                holes.append((_pos(*token.start), _pos(*token.end)))
            elif token.type == tokenize.STRING and previous_type in (
                tokenize.INDENT,
                tokenize.NEWLINE,
                tokenize.NL,
                tokenize.DEDENT,
            ):
                holes.append((_pos(*token.start), _pos(*token.end)))
            if token.type not in (tokenize.NL, tokenize.NEWLINE):
                previous_type = token.type
    except (tokenize.TokenError, IndentationError):
        return source

    chars = list(source)
    for start, end in holes:
        for index in range(start, min(end, len(chars))):
            if chars[index] != "\n":
                chars[index] = " "
    return "".join(chars)
