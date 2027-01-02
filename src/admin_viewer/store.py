import sqlite3
import time
from pathlib import Path
from typing import Any

from werkzeug.security import check_password_hash, generate_password_hash


class AdminStore:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def initialize(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS admins (
                    username TEXT PRIMARY KEY,
                    password_hash TEXT NOT NULL,
                    display_name TEXT,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    last_login_at INTEGER
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    username TEXT,
                    target_id TEXT,
                    redacted_query TEXT,
                    source_ip TEXT,
                    created_at INTEGER NOT NULL
                )
                """
            )

    def upsert_admin(
        self, username: str, password: str, display_name: str | None = None
    ) -> None:
        now = int(time.time())
        password_hash = generate_password_hash(password)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO admins (
                    username, password_hash, display_name, status, created_at, updated_at
                )
                VALUES (?, ?, ?, 'active', ?, ?)
                ON CONFLICT(username) DO UPDATE SET
                    password_hash = excluded.password_hash,
                    display_name = COALESCE(excluded.display_name, admins.display_name),
                    status = 'active',
                    updated_at = excluded.updated_at
                """,
                (username, password_hash, display_name, now, now),
            )

    def disable_admin(self, username: str) -> bool:
        now = int(time.time())
        with self._connect() as conn:
            result = conn.execute(
                """
                UPDATE admins
                SET status = 'disabled', updated_at = ?
                WHERE username = ?
                """,
                (now, username),
            )
        return result.rowcount > 0

    def authenticate(self, username: str, password: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT username, password_hash, display_name, status
                FROM admins
                WHERE username = ?
                """,
                (username,),
            ).fetchone()
            if row is None or row["status"] != "active":
                return None
            if not check_password_hash(row["password_hash"], password):
                return None
            now = int(time.time())
            conn.execute(
                "UPDATE admins SET last_login_at = ?, updated_at = ? WHERE username = ?",
                (now, now, username),
            )
            return {
                "username": row["username"],
                "display_name": row["display_name"],
                "status": row["status"],
            }

    def record_audit(
        self,
        event_type: str,
        username: str | None,
        *,
        target_id: str | None = None,
        redacted_query: str | None = None,
        source_ip: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_events (
                    event_type, username, target_id, redacted_query, source_ip, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    event_type,
                    username,
                    target_id,
                    redacted_query,
                    source_ip,
                    int(time.time()),
                ),
            )

    def list_audit_events(self, limit: int = 100) -> list[dict[str, Any]]:
        safe_limit = min(max(int(limit), 1), 500)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT event_type, username, target_id, redacted_query, source_ip, created_at
                FROM audit_events
                ORDER BY id DESC
                LIMIT ?
                """,
                (safe_limit,),
            ).fetchall()
        return [dict(row) for row in rows]
