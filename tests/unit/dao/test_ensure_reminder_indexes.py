# -*- coding: utf-8 -*-
"""提醒索引必须开机建齐，而不是等人记得跑脚本。

`ReminderDAO.create_indexes()` 原本只有两个调用点：
`scripts/init_reminder_feature.py`，和 `dao/reminder_dao.py` 的 `__main__`。
两个都要人主动跑。生产实测（2026-08-19）的结果就是它从来没跑过：

    reminders 现有索引: _id_ / conversation_id_1 /
                       status_1_next_trigger_time_1 / reminder_id_1 /
                       user_id_1_status_1
    代码期望还有:       list_id_1_user_id_1_status_1
                       user_id_1_undo_kind_1_undo_at_-1
    reminders_archive:  集合不存在

删除改成归档之后这件事更要紧：`reminders_archive` 由首次归档写入时隐式建出，
**建出来零索引**，而撤回按 `(user_id, undo_at)` 查它，且归档只增不删。

失败不能拦启动：缺索引是慢，不是错。

这个函数**住在 DAO 层**是有原因的。第一版放在 agent_runner 里，于是测它必须
import agent_runner —— 那条链会拉进 agent_handler 的模块级
`MongoDBLockManager()`（构造时就 create_index）。结果两种毛病都撞上了：
没起 Mongo 时 import 直接挂死；打补丁绕过去，假锁管理器又被烤进 sys.modules，
毒化了同一进程里后跑的 test_reminder_group_message。
"""

import pytest

import dao.reminder_dao as reminder_dao_module
from dao.reminder_dao import ensure_indexes


@pytest.fixture()
def calls(monkeypatch):
    log = []

    class FakeDAO:
        def __init__(self, *a, **k):
            pass

        def create_indexes(self):
            log.append("created")

        def close(self):
            log.append("closed")

    monkeypatch.setattr(reminder_dao_module, "ReminderDAO", FakeDAO)
    return log


@pytest.mark.unit
class TestIndexesAreEnsured:
    def test_create_indexes_is_called(self, calls):
        assert ensure_indexes() is True
        assert "created" in calls

    def test_the_connection_is_closed(self, calls):
        ensure_indexes()

        assert calls[-1] == "closed", "开机建索引不该漏一个连接"


@pytest.mark.unit
class TestFailureDoesNotBlockStartup:
    def test_a_broken_mongo_does_not_raise(self, monkeypatch, caplog):
        """缺索引是慢，不是错；拒绝启动会把慢升级成全停。"""

        class ExplodingDAO:
            def __init__(self, *a, **k):
                raise RuntimeError("mongo down")

        monkeypatch.setattr(reminder_dao_module, "ReminderDAO", ExplodingDAO)

        with caplog.at_level("ERROR"):
            assert ensure_indexes() is False

        assert any("IndexEnsureFailed" in r.message for r in caplog.records)

    def test_a_failing_create_is_swallowed(self, monkeypatch):
        closed = []

        class HalfBrokenDAO:
            def __init__(self, *a, **k):
                pass

            def create_indexes(self):
                raise RuntimeError("index build refused")

            def close(self):
                closed.append(True)

        monkeypatch.setattr(reminder_dao_module, "ReminderDAO", HalfBrokenDAO)

        assert ensure_indexes() is False
        assert closed, "建索引失败也要把连接还回去"


@pytest.mark.unit
class TestTheArchiveIndexesAreInTheSet:
    def test_create_indexes_covers_the_archive(self):
        """归档表的索引必须在 create_indexes 里，否则开机建了也白建。"""
        import inspect

        from dao.reminder_dao import ReminderDAO

        source = inspect.getsource(ReminderDAO.create_indexes)

        assert "self.archive.create_index" in source
        assert "undo_at" in source
        assert "unique=True" in source, "归档表一条提醒只该有一份"
