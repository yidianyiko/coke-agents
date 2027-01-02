# -*- coding: utf-8 -*-
"""归档/撤回在没有事务的情况下也要能重放。

生产 Mongo 是单机（2026-08-19 实测 `hello().setName` 为空），**事务不可用**，
所以 archive/restore 的两步写没法做成原子。能做的是让每一步幂等、让中断留下
的残局朝安全的一边倒：

- 先归档、后删除。中断时提醒同时在两张表 → 它照常触发，用户看到"没删掉"，
  而这正是事实。反过来（先删后归档）中断会让提醒两张表都没有——静默丢失，
  撤回也救不回来。
- 两步都用 upsert：重试不会留下第二份；撤回撞上"主表里还在"时按已恢复处理，
  而不是抛 DuplicateKeyError。
"""

import time

import pytest
from pymongo import MongoClient

pytestmark = pytest.mark.integration

MONGO_URI = "mongodb://127.0.0.1:27017/"
DB_NAME = "coke_archive_idempotency_test"


@pytest.fixture()
def dao():
    from dao.reminder_dao import ReminderDAO

    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=2000)
    client.drop_database(DB_NAME)
    instance = ReminderDAO(mongo_uri=MONGO_URI, db_name=DB_NAME)
    instance.create_indexes()
    yield instance
    instance.close()
    client.drop_database(DB_NAME)
    client.close()


def _reminder(reminder_id="r1"):
    now = int(time.time())
    return {
        "reminder_id": reminder_id,
        "user_id": "u1",
        "title": "喝水",
        "status": "active",
        "next_trigger_time": now + 3600,
        "created_at": now,
        "recurrence": {"enabled": True, "type": "daily", "interval": 1, "max_count": 10},
    }


class TestArchiveIsReplayable:
    def test_archiving_twice_leaves_one_row(self, dao):
        """重试不该在归档表里堆出第二份。"""
        dao.collection.insert_one(_reminder())
        dao.archive_reminder("r1", "op1", int(time.time()))

        dao.collection.insert_one(_reminder())
        dao.archive_reminder("r1", "op1", int(time.time()))

        assert dao.archive.count_documents({"reminder_id": "r1"}) == 1

    def test_the_reminder_leaves_the_main_table(self, dao):
        dao.collection.insert_one(_reminder())

        dao.archive_reminder("r1", "op1", int(time.time()))

        assert dao.collection.count_documents({"reminder_id": "r1"}) == 0
        assert dao.archive.count_documents({"reminder_id": "r1"}) == 1

    def test_every_field_survives_the_move(self, dao):
        """归档是"整条搬走"，撤回要逐字还原——包括 max_count。"""
        dao.collection.insert_one(_reminder())

        archived = dao.archive_reminder("r1", "op1", int(time.time()))

        assert archived["recurrence"]["max_count"] == 10
        assert archived["title"] == "喝水"


class TestRestoreSurvivesAHalfDoneArchive:
    def test_restore_when_the_row_is_still_in_the_main_table(self, dao):
        """归档停在"已写归档、未删主表"时，撤回必须算成功而不是抛异常。

        主表 reminder_id 是唯一索引，旧实现在这里 insert_one 会直接
        DuplicateKeyError —— 而事实是这条提醒本来就还在，撤回该成功。
        """
        dao.collection.insert_one(_reminder())
        dao.archive.insert_one({**_reminder(), "undo_kind": "delete", "undo_at": 1})

        restored = dao.restore_archived("r1")

        assert restored is not None
        assert dao.collection.count_documents({"reminder_id": "r1"}) == 1
        assert dao.archive.count_documents({"reminder_id": "r1"}) == 0

    def test_normal_restore_round_trip(self, dao):
        dao.collection.insert_one(_reminder())
        dao.archive_reminder("r1", "op1", int(time.time()))

        restored = dao.restore_archived("r1")

        assert restored["title"] == "喝水"
        assert restored["recurrence"]["max_count"] == 10
        assert "undo_at" not in restored, "撤回坐标不该跟着回到主表"
        assert dao.collection.count_documents({"reminder_id": "r1"}) == 1
        assert dao.archive.count_documents({"reminder_id": "r1"}) == 0

    def test_restoring_twice_is_harmless(self, dao):
        dao.collection.insert_one(_reminder())
        dao.archive_reminder("r1", "op1", int(time.time()))
        dao.restore_archived("r1")

        assert dao.restore_archived("r1") is None
        assert dao.collection.count_documents({"reminder_id": "r1"}) == 1


class TestTheArchiveRefusesDuplicates:
    def test_reminder_id_is_unique_in_the_archive(self, dao):
        from pymongo.errors import DuplicateKeyError

        dao.archive.insert_one({**_reminder(), "undo_at": 1})

        with pytest.raises(DuplicateKeyError):
            dao.archive.insert_one({**_reminder(), "undo_at": 2})
