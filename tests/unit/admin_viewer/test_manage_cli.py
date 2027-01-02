import pytest

from admin_viewer.store import AdminStore

run = pytest.importorskip("scripts.admin_viewer_manage").run


def test_cli_create_admin_and_disable(tmp_path):
    db_path = tmp_path / "admin.sqlite3"

    assert (
        run(
            [
                "--db",
                str(db_path),
                "create-admin",
                "--username",
                "pm",
                "--password",
                "secret-password",
            ]
        )
        == 0
    )
    store = AdminStore(db_path)
    assert store.authenticate("pm", "secret-password") is not None

    assert run(["--db", str(db_path), "disable-admin", "--username", "pm"]) == 0
    assert store.authenticate("pm", "secret-password") is None


def test_cli_rotate_password(tmp_path):
    db_path = tmp_path / "admin.sqlite3"
    run(
        [
            "--db",
            str(db_path),
            "create-admin",
            "--username",
            "pm",
            "--password",
            "old-password",
        ]
    )

    assert (
        run(
            [
                "--db",
                str(db_path),
                "rotate-password",
                "--username",
                "pm",
                "--password",
                "new-password",
            ]
        )
        == 0
    )
    store = AdminStore(db_path)
    assert store.authenticate("pm", "old-password") is None
    assert store.authenticate("pm", "new-password") is not None
