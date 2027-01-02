from admin_viewer.store import AdminStore


def test_admin_store_creates_and_authenticates_user(tmp_path):
    store = AdminStore(tmp_path / "admin.sqlite3")
    store.initialize()

    store.upsert_admin("pm", "secret-password", display_name="PM")
    user = store.authenticate("pm", "secret-password")

    assert user is not None
    assert user["username"] == "pm"
    assert user["display_name"] == "PM"
    assert store.authenticate("pm", "wrong") is None


def test_admin_store_disables_user(tmp_path):
    store = AdminStore(tmp_path / "admin.sqlite3")
    store.initialize()
    store.upsert_admin("pm", "secret-password")

    assert store.disable_admin("pm")

    assert store.authenticate("pm", "secret-password") is None


def test_admin_store_writes_redacted_audit_event(tmp_path):
    store = AdminStore(tmp_path / "admin.sqlite3")
    store.initialize()

    store.record_audit(
        "search",
        "pm",
        redacted_query="[REDACTED_QUERY]",
        target_id=None,
        source_ip="127.0.0.1",
    )
    events = store.list_audit_events(limit=10)

    assert events[0]["event_type"] == "search"
    assert events[0]["redacted_query"] == "[REDACTED_QUERY]"
    assert events[0]["source_ip"] == "127.0.0.1"
