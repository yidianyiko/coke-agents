# -*- coding: utf-8 -*-
"""Unit tests for UserDAO timezone read/write"""

from unittest.mock import MagicMock

import pytest
from bson import ObjectId


def _dao_with_fake_collection(found_user=None, modified_count=1, matched_count=1):
    from dao.user_dao import UserDAO

    dao = UserDAO.__new__(UserDAO)
    dao.collection = MagicMock()
    dao.collection.update_one.return_value = MagicMock(
        modified_count=modified_count, matched_count=matched_count
    )
    dao.collection.find_one.return_value = found_user
    return dao


@pytest.mark.unit
class TestUpdateTimezone:
    def test_valid_zone_is_written(self):
        dao = _dao_with_fake_collection()
        uid = str(ObjectId())

        assert dao.update_timezone(uid, "Europe/Berlin") is True

        args = dao.collection.update_one.call_args[0]
        assert args[1] == {"$set": {"timezone": "Europe/Berlin"}}

    def test_invalid_zone_is_rejected_without_writing(self):
        dao = _dao_with_fake_collection()

        assert dao.update_timezone(str(ObjectId()), "Asia/Beijing") is False
        dao.collection.update_one.assert_not_called()

    def test_offset_form_is_normalized_before_writing(self):
        dao = _dao_with_fake_collection()

        assert dao.update_timezone(str(ObjectId()), "UTC+2") is True
        args = dao.collection.update_one.call_args[0]
        assert args[1] == {"$set": {"timezone": "Etc/GMT-2"}}

    def test_bad_user_id_returns_false(self):
        dao = _dao_with_fake_collection()

        assert dao.update_timezone("not-an-objectid", "Europe/Berlin") is False

    def test_reconfirming_the_stored_zone_is_not_a_failure(self):
        """
        Mongo reports modified_count == 0 for a $set that changes nothing.
        A user already on Europe/Berlin saying "yes, I'm in Berlin" is an
        expected input, and reporting write_failed for it would tell them
        the save broke when the value is in fact correct.
        """
        dao = _dao_with_fake_collection(modified_count=0, matched_count=1)

        assert dao.update_timezone(str(ObjectId()), "Europe/Berlin") is True

    def test_unknown_user_is_still_a_failure(self):
        """matched_count == 0 means no such user; that must stay False."""
        dao = _dao_with_fake_collection(modified_count=0, matched_count=0)

        assert dao.update_timezone(str(ObjectId()), "Europe/Berlin") is False


@pytest.mark.unit
class TestGetTimezone:
    def test_returns_stored_zone(self):
        dao = _dao_with_fake_collection({"timezone": "Europe/Berlin"})
        assert dao.get_timezone(str(ObjectId())) == "Europe/Berlin"

    def test_missing_field_falls_back(self):
        from util.timezone_util import DEFAULT_TIMEZONE

        dao = _dao_with_fake_collection({})
        assert dao.get_timezone(str(ObjectId())) == DEFAULT_TIMEZONE

    def test_missing_user_falls_back(self):
        from util.timezone_util import DEFAULT_TIMEZONE

        dao = _dao_with_fake_collection(None)
        assert dao.get_timezone(str(ObjectId())) == DEFAULT_TIMEZONE

    def test_corrupt_stored_value_falls_back(self):
        from util.timezone_util import DEFAULT_TIMEZONE

        dao = _dao_with_fake_collection({"timezone": "Asia/Beijing"})
        assert dao.get_timezone(str(ObjectId())) == DEFAULT_TIMEZONE
