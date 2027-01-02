# -*- coding: utf-8 -*-
"""**注释不许替代码背书**（Duoduo 03:5x 突变实验催生）。"""

import pytest

from tests.support.source_text import source_without_comments

_WITH_COMMENT = '''
def f():
    # 这里原本会调用 _refuse_if_scripting_her_data（已挪走）
    """文档串里也提到 _refuse_if_scripting_her_data。"""
    return 1
'''

_WITH_CALL = """
def f():
    _refuse_if_scripting_her_data("u1", "db")
    return 1
"""


@pytest.mark.unit
def test_comment_mention_does_not_count():
    assert "_refuse_if_scripting_her_data" not in source_without_comments(_WITH_COMMENT)


@pytest.mark.unit
def test_docstring_mention_does_not_count():
    assert "文档串里也提到" not in source_without_comments(_WITH_COMMENT)


@pytest.mark.unit
def test_real_call_still_counts():
    assert "_refuse_if_scripting_her_data" in source_without_comments(_WITH_CALL)


@pytest.mark.unit
def test_indented_fragment_is_handled_too():
    """缩进片段（inspect.getsource 取方法时常见）照样剥得掉注释。
    （我先写的断言是"退回原文"，**实测它处理得了**——按实测改。）"""
    fragment = "    x = 1  # _refuse_if_scripting_her_data\n"
    assert "_refuse_if_scripting_her_data" not in source_without_comments(fragment)


@pytest.mark.unit
def test_untokenizable_input_falls_back_to_raw():
    """★ 真的分不了词时退回原文——**退回的方向是"多匹配"**，
    也就是回到今天的强度，**绝不会比现在更弱**。"""
    broken = "def f(:\n  # _refuse_if_scripting_her_data\n"
    assert "_refuse_if_scripting_her_data" in source_without_comments(broken)
