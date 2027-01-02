# -*- coding: utf-8 -*-
"""身份收敛钉（coke-capture-acceptance 1442 事故：e2e/工具 6 处硬编码
她本人账号，谁忘设环境变量谁就往她的数据里写）。

收敛目标=电池 id ba77e12a77e12a77e12a77e1（与 scripts/test_battery.py
同一枚，勿发明第二个）。剩余两处她本人 id 字面量：terminal_chat 的
拒绝名单（门卫不是身份）、scripts/local_test_stack.py（她手测栈的
既有数据绑在这个 id 上，迁移要连库里数据一起搬——登记待 Duoduo/Eva
定，不静默换）。
"""

import importlib.util

import pytest

_REAL_USER_ID = "692c14aaa538f0baad5561b3"
_BATTERY_USER_ID = "ba77e12a77e12a77e12a77e1"


def _load_terminal_chat():
    spec = importlib.util.spec_from_file_location(
        "terminal_chat_under_test", "src/connector/terminal/terminal_chat.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.unit
class TestIdentityConsolidation:
    def test_terminal_chat_default_is_battery_not_her(self, monkeypatch):
        monkeypatch.delenv("COKE_TEST_USER_ID", raising=False)
        module = _load_terminal_chat()
        assert module.USER_ID == _BATTERY_USER_ID

    def test_terminal_chat_refuses_her_id(self):
        """阳性对照：解析到她本人 id → 拒绝启动，不是默默用。"""
        module = _load_terminal_chat()
        module.USER_ID = _REAL_USER_ID
        with pytest.raises(SystemExit):
            module.initialize_clients()

    def test_no_new_hardcoded_real_id_sites(self):
        """全仓 grep 钉：她本人 id 只许存在于登记过的两处（门卫名单、
        手测栈——后者待迁移，见模块 docstring）。新增第三处即红。"""
        import subprocess

        result = subprocess.run(
            [
                "grep",
                "-rl",
                _REAL_USER_ID,
                "--include=*.py",
                "src/agent",
                "tests",
                "scripts",
                "src/connector",
                "src/dao",
            ],
            capture_output=True,
            text=True,
        )
        found = set(filter(None, result.stdout.strip().splitlines()))
        allowed = {
            "src/connector/terminal/terminal_chat.py",
            "src/connector/terminal/terminal_test_client.py",
            "scripts/local_test_stack.py",
            "tests/unit/test_identity_guard.py",
        }
        assert found <= allowed, found - allowed


@pytest.mark.unit
class TestManualSessionGrant:
    """门卫拦对了机器、拦错了她本人（2026-08-14 实撞：她开手测聊天窗
    被挡在门外）。她那 30 条提醒 18 条笔记就绑在这个 id 上——**她本人
    用自己的号是这条路的全部意义**。

    所以放行只留给**她亲手起的那条路**，且**放行必须留痕**：
    自动化脚本、e2e、探针一律拿不到那个授权。
    """

    def test_her_id_still_refused_without_grant(self, monkeypatch):
        """没有授权 → 照旧拒绝（自动化脚本走的就是这条）。"""
        monkeypatch.delenv("COKE_LOCAL_MANUAL_SESSION", raising=False)
        module = _load_terminal_chat()
        module.USER_ID = _REAL_USER_ID
        with pytest.raises(SystemExit):
            module.initialize_clients()

    def test_her_id_allowed_with_explicit_manual_grant(self, monkeypatch):
        """有授权（**tty + 环境变量两个都成立**）→ 放行。这里只验"门开了"，
        后面的 Mongo 连接不在本钉辖区。"""
        monkeypatch.setenv("COKE_LOCAL_MANUAL_SESSION", "1")
        module = _load_terminal_chat()
        module.USER_ID = _REAL_USER_ID

        class _Tty:
            @staticmethod
            def isatty():
                return True

        monkeypatch.setattr(module.sys, "stdin", _Tty())
        try:
            module.initialize_clients()
        except SystemExit:
            pytest.fail("显式手测授权下不该拒绝启动")
        except Exception:
            pass

    def test_grant_leaves_a_trace(self, monkeypatch, capsys):
        """放行必须留痕——静默放行的门卫等于没有门卫。"""
        monkeypatch.setenv("COKE_LOCAL_MANUAL_SESSION", "1")
        module = _load_terminal_chat()
        module.USER_ID = _REAL_USER_ID

        class _Tty:
            @staticmethod
            def isatty():
                return True

        monkeypatch.setattr(module.sys, "stdin", _Tty())
        assert module._manual_session_granted() is True
        assert "[ManualSession]" in capsys.readouterr().out

    def test_only_the_manual_path_sets_the_grant(self):
        """结构钉：**只有 local_test_stack.py chat 这一条路**设这个变量；
        探针/e2e/脚本里出现即红（授权泄漏到自动化＝门卫失效）。"""
        import subprocess

        result = subprocess.run(
            [
                "grep",
                "-rl",
                "COKE_LOCAL_MANUAL_SESSION",
                "--include=*.py",
                "src/agent",
                "tests",
                "scripts",
                "src/connector",
            ],
            capture_output=True,
            text=True,
        )
        found = set(filter(None, result.stdout.strip().splitlines()))
        required = {
            "src/connector/terminal/terminal_chat.py",
            "tests/unit/test_identity_guard.py",
        }
        assert required <= found <= required | {"scripts/local_test_stack.py"}, found


@pytest.mark.unit
class TestScriptCannotWriteHerData:
    """★ 真正污染过她数据的那扇门（Duoduo c423eb62）：8/11 那 56 条重复
    笔记是**脚本**写的，而 8/12 的闸装在了人手打字那扇门上——**拦住了
    她本人，放过了真正的风险**。

    **判据不在身份上，在"谁在动手 + 动的是谁的库"上**：
      脚本 + 她的号 + **她的库**   → 拒绝（事故形状）
      脚本 + 她的号 + **自己的库** → 放行（探针就是这么用的）
    """

    def _client_module(self):
        spec = importlib.util.spec_from_file_location(
            "ttc_under_test", "src/connector/terminal/terminal_test_client.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_script_writing_her_db_is_refused(self):
        module = self._client_module()
        with pytest.raises(SystemExit) as excinfo:
            module._refuse_if_scripting_her_data(_REAL_USER_ID, "coke_local_manual")
        assert "56 条" in str(excinfo.value)

    def test_script_writing_its_own_db_is_allowed(self):
        """探针用同一个 id 写自己的库——**要禁的是往她库里写，不是这个 id**。"""
        module = self._client_module()
        module._refuse_if_scripting_her_data(_REAL_USER_ID, "coke_local_duoduo")
        module._refuse_if_scripting_her_data(_REAL_USER_ID, "coke_local_fable")

    def test_battery_id_anywhere_is_allowed(self):
        module = self._client_module()
        module._refuse_if_scripting_her_data(_BATTERY_USER_ID, "coke_local_manual")

    def test_guard_runs_at_construction_not_at_write(self, monkeypatch):
        """闸装在"要写库之前"：构造出来就已经能写了，**装在某个方法里
        等于漏掉别的方法**。

        ★ 判据从**源码里有没有这行**改成**构造它会不会被拒**
        （Duoduo 03:5x 突变测试）：他把那一行换成一句提到函数名的注释，
        **这枚钉照样绿**——`assert "…" in source` 会把注释当成实现，
        **我们最贵的那道闸可以被一句注释保送过关**。
        文本断言让钉子替注释背书；**行为断言让它替行为背书。**
        """
        module = self._client_module()

        class _FakeDB:
            name = "coke_local_manual"

        class _FakeMongo:
            db = _FakeDB()

        monkeypatch.setattr(module, "MongoDBBase", lambda *a, **k: _FakeMongo())
        with pytest.raises(SystemExit):
            module.TerminalTestClient(user_id=_REAL_USER_ID, character_id="c1")

    def test_construction_is_allowed_for_its_own_db(self):
        """反向：同一个 id 写自己的库照旧放行——**要禁的是往她库里写**。"""
        module = self._client_module()

        class _FakeDB:
            name = "coke_local_fable"

        class _FakeMongo:
            db = _FakeDB()

        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(module, "MongoDBBase", lambda *a, **k: _FakeMongo())
        try:
            module.TerminalTestClient(user_id=_REAL_USER_ID, character_id="c1")
        except SystemExit:
            pytest.fail("写自己的库不该被拒")
        finally:
            monkeypatch.undo()

    def test_env_alone_without_tty_is_refused(self, monkeypatch):
        """★ 判据4（伪造检验）：脚本设了环境变量但**没有 tty** → 仍然拒绝。

        承重的那根是 **isatty（性质）** 不是环境变量（约定）——脚本一样能
        设环境变量，但要伪造 tty 得专门去开 pty。**别证明"我没做别的"，
        要证明"它做不到别的"。**
        """
        import io

        monkeypatch.setenv("COKE_LOCAL_MANUAL_SESSION", "1")
        module = _load_terminal_chat()
        module.USER_ID = _REAL_USER_ID
        monkeypatch.setattr(module.sys, "stdin", io.StringIO())
        with pytest.raises(SystemExit):
            module.initialize_clients()

    def test_tty_alone_without_env_is_refused(self, monkeypatch):
        """反向：光有终端也不够——两个都成立才放行（第二道仍在）。"""
        monkeypatch.delenv("COKE_LOCAL_MANUAL_SESSION", raising=False)
        module = _load_terminal_chat()
        module.USER_ID = _REAL_USER_ID

        class _Tty:
            @staticmethod
            def isatty():
                return True

        monkeypatch.setattr(module.sys, "stdin", _Tty())
        with pytest.raises(SystemExit):
            module.initialize_clients()

    def test_tty_plus_env_grants(self, monkeypatch):
        monkeypatch.setenv("COKE_LOCAL_MANUAL_SESSION", "1")
        module = _load_terminal_chat()
        module.USER_ID = _REAL_USER_ID

        class _Tty:
            @staticmethod
            def isatty():
                return True

        monkeypatch.setattr(module.sys, "stdin", _Tty())
        assert module._manual_session_granted() is True
