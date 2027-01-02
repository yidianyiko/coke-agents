import pytest


@pytest.mark.unit
def test_projection_preserves_stored_title(monkeypatch):
    import importlib
    import sys

    importlib.import_module("agent.tools.context_retrieve_tool")
    crt = sys.modules["agent.tools.context_retrieve_tool"]

    class _DAO:
        def find_reminders_by_user(self, user_id, status=None):
            return [{"title": "叫我起床", "next_trigger_time": 9999999999}]

        def close(self):
            pass

    import dao.reminder_dao as rd

    monkeypatch.setattr(rd, "ReminderDAO", lambda: _DAO())
    projection = crt.build_reminders_projection("u1", "Asia/Shanghai")
    assert "叫我起床" in projection
