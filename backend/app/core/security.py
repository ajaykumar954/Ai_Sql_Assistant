"""Security helpers: filename sanitising, session-id validation, text cleaning, RBAC, and SQL confirmation tokens."""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
import unicodedata
import re
from dataclasses import dataclass
from pathlib import PurePath
from typing import Dict, Optional, Set

from app.core.exceptions import BadRequestError

_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_FILENAME_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
ALLOWED_UPLOAD_EXTENSIONS = {".txt", ".pdf"}
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}

READ_OPERATIONS: Set[str] = {"SELECT", "WITH", "UNION", "INTERSECT", "EXCEPT"}
WRITE_DML_OPERATIONS: Set[str] = {"INSERT", "UPDATE", "DELETE"}
DDL_OPERATIONS: Set[str] = {"CREATE", "ALTER"}
DESTRUCTIVE_DDL_OPERATIONS: Set[str] = {"DROP", "TRUNCATE"}

ROLE_PERMISSIONS: Dict[str, Set[str]] = {
    "readonly": set(READ_OPERATIONS),
    "editor": set(READ_OPERATIONS) | set(WRITE_DML_OPERATIONS),
    "admin": set(READ_OPERATIONS) | set(WRITE_DML_OPERATIONS) | set(DDL_OPERATIONS),
}


def normalize_role(role: Optional[str], default: str = "readonly") -> str:
    r = (role or default or "readonly").strip().lower()
    if r not in ROLE_PERMISSIONS:
        raise BadRequestError(f"Unsupported role '{role}'. Must be one of: readonly, editor, admin.")
    return r


def allowed_operations_for_role(role: str, allow_drop: bool = False) -> Set[str]:
    norm = normalize_role(role)
    ops = set(ROLE_PERMISSIONS[norm])
    if allow_drop and norm == "admin":
        ops |= DESTRUCTIVE_DDL_OPERATIONS
    return ops


@dataclass
class PendingConfirmation:
    token: str
    sql_hash: str
    database: str
    statement_type: str
    role: str
    expires_at: float


class ConfirmationStore:
    """Thread-safe short-lived token store binding user confirmation to the exact validated SQL."""

    def __init__(self, ttl_seconds: int = 600):
        self._ttl = max(30, int(ttl_seconds))
        self._tokens: Dict[str, PendingConfirmation] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _hash_sql(normalized_sql: str, database: str, statement_type: str) -> str:
        payload = f"{database}\x00{statement_type}\x00{normalized_sql.strip()}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def issue(self, normalized_sql: str, database: str, statement_type: str, role: str) -> str:
        token = secrets.token_urlsafe(24)
        now = time.monotonic()
        entry = PendingConfirmation(
            token=token,
            sql_hash=self._hash_sql(normalized_sql, database, statement_type),
            database=database,
            statement_type=statement_type,
            role=role,
            expires_at=now + self._ttl,
        )
        with self._lock:
            self._prune_locked(now)
            self._tokens[token] = entry
        return token

    def verify_and_consume(self, token: Optional[str], normalized_sql: str, database: str, statement_type: str) -> bool:
        if not token:
            return False
        now = time.monotonic()
        expected = self._hash_sql(normalized_sql, database, statement_type)
        with self._lock:
            self._prune_locked(now)
            entry = self._tokens.get(token)
            if entry is None:
                return False
            if entry.expires_at < now or not secrets.compare_digest(entry.sql_hash, expected):
                return False
            del self._tokens[token]
            return True

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, v in self._tokens.items() if v.expires_at < now]
        for k in expired:
            del self._tokens[k]


def validate_session_id(session_id: str) -> str:
    if not isinstance(session_id, str) or not _SESSION_RE.match(session_id):
        raise BadRequestError("session_id must be 8-64 characters: letters, digits, '-' or '_'.")
    return session_id


def sanitize_filename(name: str, default: str = "file", max_length: int = 100) -> str:
    """Return a filesystem-safe filename (no paths, no control chars, no reserved names)."""
    name = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii")
    name = PurePath(name.replace("\\", "/")).name  # drop any directory components
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    stem = _FILENAME_SAFE.sub("_", stem).strip("._-") or default
    ext = _FILENAME_SAFE.sub("", ext).lower()[:10]
    if stem.lower() in _WINDOWS_RESERVED:
        stem = f"_{stem}"
    room = max_length - (len(ext) + 1 if ext else 0)
    stem = stem[:room]
    return f"{stem}.{ext}" if ext else stem


def clean_text(text: str) -> str:
    """Strip NULs/control characters and normalise whitespace for ingestion."""
    text = text.replace("\x00", "")
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def sanitize_untrusted_value(value: object, max_len: int = 40) -> str:
    """Make a database value safe to embed in an indexed document (single line, bounded)."""
    s = re.sub(r"\s+", " ", str(value)).strip()
    s = "".join(ch for ch in s if unicodedata.category(ch)[0] != "C")
    return s[:max_len]
