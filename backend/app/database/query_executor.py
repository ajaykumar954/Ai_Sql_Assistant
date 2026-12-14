"""Executes ALREADY-VALIDATED SQL with strict limits and separation between read-only and write transactions."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from app.core.exceptions import PermissionDeniedError, QueryExecutionError, QueryTimeoutError
from app.utils.formatting import rows_to_json_safe, to_json_safe

logger = logging.getLogger(__name__)

_MYSQL_TIMEOUT_CODES = {3024, 1317, 2013}
_MYSQL_PERMISSION_CODES = {1142, 1143, 1044, 1227}


@dataclass
class RawResult:
    columns: List[str]
    rows: List[List[Any]]
    truncated: bool
    duration_ms: float


@dataclass
class WriteResult:
    affected_rows: int
    lastrowid: Optional[int]
    duration_ms: float


def _error_code(exc: Exception) -> Optional[int]:
    orig = getattr(exc, "orig", None)
    if orig is not None and getattr(orig, "args", None) and isinstance(orig.args[0], int):
        return orig.args[0]
    return None


def _prepare_session(conn, engine: Engine, timeout_seconds: int, *, readonly: bool = True) -> None:
    """Defense in depth: transaction access mode + server-side statement timeout (MySQL)."""
    if engine.dialect.name != "mysql":
        return
    conn.exec_driver_sql("SET SESSION TRANSACTION READ ONLY" if readonly else "SET SESSION TRANSACTION READ WRITE")
    try:
        conn.exec_driver_sql(f"SET SESSION MAX_EXECUTION_TIME={int(timeout_seconds) * 1000}")
    except SQLAlchemyError:
        logger.debug("MAX_EXECUTION_TIME not supported by this server; relying on driver read timeout.")


def _map_dbapi_error(exc: DBAPIError, timeout_seconds: int) -> None:
    code = _error_code(exc)
    if code in _MYSQL_TIMEOUT_CODES:
        raise QueryTimeoutError(f"The query exceeded the {timeout_seconds}s execution limit.") from None
    if code in _MYSQL_PERMISSION_CODES:
        raise PermissionDeniedError(
            "Database permission denied: the active database account does not have privileges for this operation."
        ) from None
    message = str(getattr(exc, "orig", exc))
    logger.info("Query failed (code=%s)", code)
    raise QueryExecutionError(f"The database could not run the query: {message[:300]}") from None


def execute_readonly(
    engine: Engine,
    sql: str,
    *,
    max_rows: int,
    timeout_seconds: int,
    params: Optional[Dict[str, Any]] = None,
) -> RawResult:
    started = time.perf_counter()
    try:
        with engine.connect() as conn:
            _prepare_session(conn, engine, timeout_seconds, readonly=True)
            if params:
                result = conn.execute(text(sql), params)  # bound parameters (:name)
            else:
                # no_parameters: send the text verbatim so '%' / ':' inside literals are untouched
                result = conn.execution_options(no_parameters=True).exec_driver_sql(sql)
            columns = [str(c) for c in result.keys()]
            fetched = result.fetchmany(max_rows + 1)
            result.close()
            conn.rollback()
    except DBAPIError as exc:
        _map_dbapi_error(exc, timeout_seconds)
    except SQLAlchemyError as exc:
        raise QueryExecutionError(f"Query execution failed ({type(exc).__name__}).") from None
    truncated = len(fetched) > max_rows
    rows = rows_to_json_safe(fetched[:max_rows])
    return RawResult(columns=columns, rows=rows, truncated=truncated, duration_ms=round((time.perf_counter() - started) * 1000, 2))


def execute_write(
    engine: Engine,
    sql: str,
    *,
    timeout_seconds: int,
    params: Optional[Dict[str, Any]] = None,
) -> WriteResult:
    """Execute an ALREADY-VALIDATED and CONFIRMED DML/DDL statement inside an explicit transaction."""
    started = time.perf_counter()
    try:
        with engine.begin() as conn:
            _prepare_session(conn, engine, timeout_seconds, readonly=False)
            if params:
                result = conn.execute(text(sql), params)
            else:
                result = conn.execution_options(no_parameters=True).exec_driver_sql(sql)
            affected = int(result.rowcount) if result.rowcount is not None and result.rowcount >= 0 else 0
            last_id = getattr(result, "lastrowid", None)
            result.close()
    except DBAPIError as exc:
        _map_dbapi_error(exc, timeout_seconds)
    except SQLAlchemyError as exc:
        raise QueryExecutionError(f"Write operation failed ({type(exc).__name__}).") from None
    return WriteResult(
        affected_rows=affected,
        lastrowid=int(last_id) if isinstance(last_id, int) and last_id > 0 else None,
        duration_ms=round((time.perf_counter() - started) * 1000, 2),
    )


def explain_query(engine: Engine, sql: str, timeout_seconds: int = 15) -> List[Dict[str, Any]]:
    """Run EXPLAIN for an already-validated SELECT. Returns plan rows as dictionaries."""
    prefix = {"mysql": "EXPLAIN ", "sqlite": "EXPLAIN QUERY PLAN "}.get(engine.dialect.name)
    if prefix is None:
        raise QueryExecutionError(f"EXPLAIN is not supported for the '{engine.dialect.name}' dialect.")
    try:
        with engine.connect() as conn:
            _prepare_session(conn, engine, timeout_seconds, readonly=True)
            result = conn.execution_options(no_parameters=True).exec_driver_sql(prefix + sql)
            keys = [str(k) for k in result.keys()]
            plan = [{k: to_json_safe(v) for k, v in zip(keys, row)} for row in result.fetchall()]
            conn.rollback()
        return plan
    except SQLAlchemyError as exc:
        message = str(getattr(exc, "orig", exc))
        raise QueryExecutionError(f"EXPLAIN failed: {message[:300]}") from None
