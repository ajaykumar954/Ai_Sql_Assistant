"""Application-owned SQLite store for query audit history and chat messages (separate from the target DB)."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

_SCHEMA = """
CREATE TABLE IF NOT EXISTS query_history (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id         TEXT,
    database_name      TEXT,
    question           TEXT,
    sql_text           TEXT NOT NULL,
    status             TEXT NOT NULL,
    statement_type     TEXT,
    operation_category TEXT DEFAULT 'read',
    confirmed          INTEGER DEFAULT 0,
    user_role          TEXT,
    db_user            TEXT,
    affected_rows      INTEGER,
    error              TEXT,
    duration_ms        REAL,
    row_count          INTEGER,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_history_created ON query_history(created_at DESC);
CREATE TABLE IF NOT EXISTS chat_messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    sql_text   TEXT,
    history_id INTEGER,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_session ON chat_messages(session_id, id);
"""

_AUDIT_MIGRATIONS = [
    ("statement_type", "TEXT"),
    ("operation_category", "TEXT DEFAULT 'read'"),
    ("confirmed", "INTEGER DEFAULT 0"),
    ("user_role", "TEXT"),
    ("db_user", "TEXT"),
    ("affected_rows", "INTEGER"),
]

STATUS_GENERATED = "generated"
STATUS_SUCCESS = "success"
STATUS_FAILED = "failed"
STATUS_REJECTED = "rejected"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class HistoryDB:
    def __init__(self, path: Path | str):
        self._path = str(path)
        if self._path != ":memory:":
            Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._tx() as c:
            c.executescript(_SCHEMA)
            cols = {row["name"] for row in c.execute("PRAGMA table_info(query_history)").fetchall()}
            for name, col_type in _AUDIT_MIGRATIONS:
                if name not in cols:
                    c.execute(f"ALTER TABLE query_history ADD COLUMN {name} {col_type}")

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ---- query audit history ----
    def add_query(
        self,
        *,
        sql: str,
        status: str,
        question: Optional[str] = None,
        session_id: Optional[str] = None,
        database_name: Optional[str] = None,
        statement_type: Optional[str] = None,
        operation_category: str = "read",
        confirmed: bool = False,
        user_role: Optional[str] = None,
        db_user: Optional[str] = None,
        affected_rows: Optional[int] = None,
        error: Optional[str] = None,
        duration_ms: Optional[float] = None,
        row_count: Optional[int] = None,
    ) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO query_history "
                "(session_id, database_name, question, sql_text, status, statement_type, operation_category, "
                "confirmed, user_role, db_user, affected_rows, error, duration_ms, row_count, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    session_id,
                    database_name,
                    question,
                    sql,
                    status,
                    statement_type,
                    operation_category,
                    1 if confirmed else 0,
                    user_role,
                    db_user,
                    affected_rows,
                    error,
                    duration_ms,
                    row_count,
                    _now(),
                ),
            )
            return int(cur.lastrowid)

    def update_query(
        self,
        history_id: int,
        *,
        status: str,
        sql: Optional[str] = None,
        statement_type: Optional[str] = None,
        operation_category: Optional[str] = None,
        confirmed: Optional[bool] = None,
        user_role: Optional[str] = None,
        db_user: Optional[str] = None,
        affected_rows: Optional[int] = None,
        error: Optional[str] = None,
        duration_ms: Optional[float] = None,
        row_count: Optional[int] = None,
    ) -> bool:
        conf_val = None if confirmed is None else (1 if confirmed else 0)
        with self._tx() as c:
            cur = c.execute(
                "UPDATE query_history SET status=?, sql_text=COALESCE(?, sql_text), "
                "statement_type=COALESCE(?, statement_type), operation_category=COALESCE(?, operation_category), "
                "confirmed=COALESCE(?, confirmed), user_role=COALESCE(?, user_role), db_user=COALESCE(?, db_user), "
                "affected_rows=COALESCE(?, affected_rows), error=?, duration_ms=?, row_count=? WHERE id=?",
                (
                    status,
                    sql,
                    statement_type,
                    operation_category,
                    conf_val,
                    user_role,
                    db_user,
                    affected_rows,
                    error,
                    duration_ms,
                    row_count,
                    history_id,
                ),
            )
            return cur.rowcount > 0

    @staticmethod
    def _row_dict(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["confirmed"] = bool(d.get("confirmed"))
        return d

    def get_query(self, history_id: int) -> Optional[Dict[str, Any]]:
        with self._tx() as c:
            row = c.execute("SELECT * FROM query_history WHERE id=?", (history_id,)).fetchone()
        return self._row_dict(row) if row else None

    def list_queries(self, search: Optional[str] = None, limit: int = 50, offset: int = 0) -> tuple[List[Dict[str, Any]], int]:
        where, args = "", []
        if search:
            like = f"%{search}%"
            where = "WHERE question LIKE ? OR sql_text LIKE ? OR status LIKE ? OR COALESCE(statement_type,'') LIKE ?"
            args = [like, like, like, like]
        with self._tx() as c:
            total = c.execute(f"SELECT COUNT(*) FROM query_history {where}", args).fetchone()[0]
            rows = c.execute(
                f"SELECT * FROM query_history {where} ORDER BY id DESC LIMIT ? OFFSET ?", [*args, limit, offset]
            ).fetchall()
        return [self._row_dict(r) for r in rows], int(total)

    def delete_query(self, history_id: int) -> bool:
        with self._tx() as c:
            return c.execute("DELETE FROM query_history WHERE id=?", (history_id,)).rowcount > 0

    def clear_queries(self) -> int:
        with self._tx() as c:
            return c.execute("DELETE FROM query_history").rowcount

    def stats(self) -> Dict[str, int]:
        with self._tx() as c:
            rows = c.execute("SELECT status, COUNT(*) AS n FROM query_history GROUP BY status").fetchall()
        counts = {r["status"]: int(r["n"]) for r in rows}
        executed = sum(counts.get(s, 0) for s in (STATUS_SUCCESS, STATUS_FAILED, STATUS_REJECTED))
        return {
            "total_queries": executed,
            "successful_queries": counts.get(STATUS_SUCCESS, 0),
            "failed_queries": counts.get(STATUS_FAILED, 0) + counts.get(STATUS_REJECTED, 0),
            "generated_only": counts.get(STATUS_GENERATED, 0),
        }

    # ---- chat messages ----
    def add_message(
        self, session_id: str, role: str, content: str, sql: Optional[str] = None, history_id: Optional[int] = None
    ) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO chat_messages (session_id, role, content, sql_text, history_id, created_at) VALUES (?,?,?,?,?,?)",
                (session_id, role, content, sql, history_id, _now()),
            )
            return int(cur.lastrowid)

    def get_messages(self, session_id: str, limit: int = 200) -> List[Dict[str, Any]]:
        with self._tx() as c:
            rows = c.execute(
                "SELECT * FROM (SELECT * FROM chat_messages WHERE session_id=? ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                (session_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def clear_messages(self, session_id: str) -> int:
        with self._tx() as c:
            return c.execute("DELETE FROM chat_messages WHERE session_id=?", (session_id,)).rowcount

    def close(self) -> None:
        with self._lock:
            self._conn.close()
