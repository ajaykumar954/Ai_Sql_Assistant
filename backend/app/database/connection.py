"""MySQL connection management (SQLAlchemy + PyMySQL) with separate read-only and write engines. Credentials stay server-side."""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings
from app.core.exceptions import DatabaseConnectionError, DatabaseNotConnectedError, PermissionDeniedError
from app.core.security import normalize_role
from app.schemas.database import ConnectionRequest

logger = logging.getLogger(__name__)

_WRITE_GRANT_RE = re.compile(
    r"\b(ALL PRIVILEGES|INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|GRANT OPTION|FILE|SUPER|EXECUTE|REFERENCES)\b", re.I
)
_ADMIN_GRANT_RE = re.compile(r"\b(ALL PRIVILEGES|GRANT OPTION|FILE|SUPER|SHUTDOWN|CREATE USER|RELOAD)\b", re.I)


@dataclass
class ActiveConnection:
    engine: Engine
    host: str
    port: Optional[int]
    username: str
    database: str
    server_version: str
    connected_at: datetime
    is_readonly: bool = True
    warnings: List[str] = field(default_factory=list)


def _friendly_error(exc: Exception) -> str:
    """Translate driver errors into helpful messages without echoing credentials."""
    orig = getattr(exc, "orig", None)
    code = None
    if orig is not None and getattr(orig, "args", None):
        first = orig.args[0]
        code = first if isinstance(first, int) else None
    mapping = {
        1045: "Access denied: the username or password is incorrect.",
        1044: "Access denied: this user has no permission on that database.",
        1049: "The database does not exist on the server.",
        1142: "Permission denied: the database account lacks the required privilege for this operation.",
        2003: "Cannot reach the MySQL server (check host, port and that MySQL is running).",
        2005: "Unknown MySQL host name.",
        2013: "Lost connection to the MySQL server.",
        2006: "The MySQL server has gone away.",
    }
    if code in mapping:
        return mapping[code]
    if isinstance(exc, SQLAlchemyError):
        return "The database rejected the connection. Check host, port, credentials and database name."
    return f"Connection failed ({type(exc).__name__})."


class ConnectionManager:
    """Holds the active read-only connection and an optional separate write-account connection."""

    def __init__(self, settings: Settings):
        self._settings = settings
        self._active: Optional[ActiveConnection] = None
        self._write_active: Optional[ActiveConnection] = None
        self._role: str = normalize_role(settings.default_user_role, "readonly")
        self._lock = threading.RLock()

    @property
    def role(self) -> str:
        with self._lock:
            return self._role

    def set_role(self, role: str) -> str:
        norm = normalize_role(role)
        with self._lock:
            self._role = norm
        return norm

    # ---- engine construction -------------------------------------------------
    def _build_engine(self, req: ConnectionRequest, pool_size: int) -> Engine:
        timeout = req.connect_timeout or self._settings.db_connect_timeout
        url = URL.create(
            "mysql+pymysql",
            username=req.username,
            password=req.password.get_secret_value(),
            host=req.host,
            port=req.port,
            database=req.database,
            query={"charset": "utf8mb4"},
        )
        return create_engine(
            url,
            pool_size=pool_size,
            max_overflow=2,
            pool_recycle=1800,
            pool_pre_ping=True,
            connect_args={
                "connect_timeout": timeout,
                "read_timeout": self._settings.query_timeout_seconds + 10,
                "write_timeout": self._settings.query_timeout_seconds + 10,
            },
        )

    @staticmethod
    def _probe(engine: Engine, *, expect_readonly: bool = True) -> Tuple[str, bool, List[str]]:
        warnings: List[str] = []
        is_readonly = True
        with engine.connect() as conn:
            version = str(conn.execute(text("SELECT VERSION()")).scalar())
            if engine.dialect.name == "mysql":
                try:
                    grants = [str(r[0]) for r in conn.execute(text("SHOW GRANTS FOR CURRENT_USER()"))]
                    has_write = any(_WRITE_GRANT_RE.search(g.split(" ON ")[0]) for g in grants)
                    is_readonly = not has_write
                    if expect_readonly and has_write:
                        warnings.append(
                            "This MySQL account has write or administrative privileges. "
                            "Use a SELECT-only account (database/create_readonly_user.sql) for read operations."
                        )
                    elif not expect_readonly:
                        if not has_write:
                            warnings.append("The configured write account appears to have only SELECT privileges.")
                        if any(_ADMIN_GRANT_RE.search(g.split(" ON ")[0]) for g in grants):
                            warnings.append(
                                "The write account has broad administrative privileges; prefer least-privilege grants (database/create_write_user.sql)."
                            )
                except SQLAlchemyError:
                    warnings.append("Could not verify the account's privileges (SHOW GRANTS failed).")
        return version, is_readonly, warnings

    # ---- public API ----------------------------------------------------------
    def test(self, req: ConnectionRequest) -> tuple[str, float, List[str]]:
        engine = self._build_engine(req, pool_size=1)
        started = time.perf_counter()
        try:
            version, _, warnings = self._probe(engine, expect_readonly=True)
        except Exception as exc:  # noqa: BLE001 - mapped to a friendly error below
            logger.warning("Connection test failed: %s", type(exc).__name__)
            raise DatabaseConnectionError(_friendly_error(exc)) from None
        finally:
            engine.dispose()
        return version, round((time.perf_counter() - started) * 1000, 1), warnings

    def connect(self, req: ConnectionRequest) -> ActiveConnection:
        engine = self._build_engine(req, pool_size=self._settings.db_pool_size)
        try:
            version, is_ro, warnings = self._probe(engine, expect_readonly=True)
        except Exception as exc:  # noqa: BLE001
            engine.dispose()
            logger.warning("Connect failed: %s", type(exc).__name__)
            raise DatabaseConnectionError(_friendly_error(exc)) from None
        if not is_ro and self._settings.require_readonly_account:
            engine.dispose()
            raise DatabaseConnectionError(
                "REQUIRE_READONLY_ACCOUNT is enabled and this MySQL account has write privileges."
            )
        active = ActiveConnection(
            engine=engine,
            host=req.host,
            port=req.port,
            username=req.username,
            database=req.database,
            server_version=version,
            connected_at=datetime.now(timezone.utc),
            is_readonly=is_ro,
            warnings=warnings,
        )
        self._swap(active)
        logger.info("Connected to database '%s' on %s:%s as '%s'", req.database, req.host, req.port, req.username)

        # Optionally connect separate write account if provided on the request or configured in Settings.
        write_user = req.write_username or self._settings.write_db_user
        write_pw = req.write_password.get_secret_value() if req.write_password is not None else self._settings.write_db_password
        if write_user:
            self.connect_write(
                ConnectionRequest(
                    host=req.host,
                    port=req.port,
                    username=write_user,
                    password=write_pw,
                    database=req.database,
                    connect_timeout=req.connect_timeout,
                )
            )
        else:
            self.disconnect_write()
        return active

    def connect_write(self, req: ConnectionRequest) -> ActiveConnection:
        """Connect a separate least-privilege account dedicated to confirmed DML/DDL operations."""
        primary = self.require()
        if req.database != primary.database or req.host != primary.host or req.port != primary.port:
            raise DatabaseConnectionError("Write account must target the same host, port, and database as the active connection.")
        engine = self._build_engine(req, pool_size=max(1, min(3, self._settings.db_pool_size)))
        try:
            version, is_ro, warnings = self._probe(engine, expect_readonly=False)
        except Exception as exc:  # noqa: BLE001
            engine.dispose()
            logger.warning("Write account connect failed: %s", type(exc).__name__)
            raise DatabaseConnectionError(_friendly_error(exc)) from None
        write_conn = ActiveConnection(
            engine=engine,
            host=req.host,
            port=req.port,
            username=req.username,
            database=req.database,
            server_version=version,
            connected_at=datetime.now(timezone.utc),
            is_readonly=is_ro,
            warnings=warnings,
        )
        with self._lock:
            old, self._write_active = self._write_active, write_conn
        if old is not None:
            old.engine.dispose()
        logger.info("Connected separate write account '%s' for database '%s'", req.username, req.database)
        return write_conn

    def attach_engine(self, engine: Engine, database: str, label: str = "attached", write_engine: Optional[Engine] = None) -> ActiveConnection:
        """Attach already-built engine(s) (used by tests and scripts, not by the REST API)."""
        active = ActiveConnection(
            engine=engine,
            host=label,
            port=None,
            username=label,
            database=database,
            server_version=engine.dialect.name,
            connected_at=datetime.now(timezone.utc),
            is_readonly=False if write_engine is None and engine.dialect.name != "mysql" else True,
        )
        self._swap(active)
        if write_engine is not None:
            w = ActiveConnection(
                engine=write_engine,
                host=label,
                port=None,
                username=f"{label}_rw",
                database=database,
                server_version=write_engine.dialect.name,
                connected_at=datetime.now(timezone.utc),
                is_readonly=False,
            )
            with self._lock:
                old_w, self._write_active = self._write_active, w
            if old_w is not None:
                old_w.engine.dispose()
        else:
            self.disconnect_write()
        return active

    def _swap(self, active: ActiveConnection) -> None:
        with self._lock:
            old, self._active = self._active, active
        if old is not None and old.engine is not active.engine:
            old.engine.dispose()

    def disconnect_write(self) -> bool:
        with self._lock:
            old, self._write_active = self._write_active, None
        if old is None:
            return False
        old.engine.dispose()
        return True

    def disconnect(self) -> bool:
        self.disconnect_write()
        with self._lock:
            old, self._active = self._active, None
        if old is None:
            return False
        old.engine.dispose()
        logger.info("Disconnected from database '%s'", old.database)
        return True

    @property
    def active(self) -> Optional[ActiveConnection]:
        return self._active

    @property
    def write_active(self) -> Optional[ActiveConnection]:
        return self._write_active

    @property
    def is_connected(self) -> bool:
        return self._active is not None

    @property
    def has_write_account(self) -> bool:
        return self._write_active is not None

    def require(self) -> ActiveConnection:
        active = self._active
        if active is None:
            raise DatabaseNotConnectedError("No database is connected. Connect to a MySQL database first (Settings page).")
        return active

    def engine_for_operation(self, operation_category: str) -> Tuple[Engine, str]:
        """Return (engine, db_username) enforcing separate accounts for read vs write/ddl."""
        primary = self.require()
        if operation_category == "read":
            return primary.engine, primary.username
        write = self._write_active
        if write is not None:
            return write.engine, write.username
        if primary.engine.dialect.name != "mysql" and not primary.is_readonly:
            # Attached test/SQLite engine with write capability
            return primary.engine, primary.username
        if not primary.is_readonly and not self._settings.require_readonly_account:
            # Primary MySQL connection has write privileges and no separate write account was configured
            return primary.engine, primary.username
        raise PermissionDeniedError(
            "Write/DDL operations require a dedicated modification database account. "
            "Configure a write account in Settings (or WRITE_DB_USER in .env)."
        )

    @property
    def engine(self) -> Engine:
        return self.require().engine

    @property
    def database(self) -> str:
        return self.require().database
