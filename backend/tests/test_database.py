"""Database tests: schema discovery (SQLite twin), executor behaviour, and MySQL integration tests."""
import os

import pytest
from pydantic import SecretStr

from app.core.exceptions import DatabaseConnectionError, DatabaseNotConnectedError, QueryExecutionError
from app.database.connection import ConnectionManager
from app.database.query_executor import execute_readonly, explain_query
from app.database.schema_loader import discover_schema
from app.schemas.database import ConnectionRequest
from tests.sqlite_fixture import build_sqlite_engine


@pytest.fixture()
def engine():
    return build_sqlite_engine()


def test_schema_discovery_tables_columns_keys(engine):
    schema = discover_schema(engine, "company_db")
    assert set(schema.table_names()) == {"departments", "employees", "projects", "employee_projects", "salaries"}
    employees = schema.get_table("employees")
    assert employees.primary_key == ["employee_id"]
    cols = {c.name: c for c in employees.columns}
    assert cols["employee_id"].primary_key and not cols["salary"].primary_key
    assert "salary" in cols and "hire_date" in cols
    assert schema.get_table("employee_projects").primary_key == ["employee_id", "project_id"]
    assert schema.fingerprint


def test_schema_cache_invalidates_when_active_engine_changes(container):
    first = build_sqlite_engine()
    container.connections.attach_engine(first, "company_db")
    first_schema = container.db_service.schema()
    second = build_sqlite_engine()
    container.connections.attach_engine(second, "company_db")
    second_schema = container.db_service.schema()
    assert first_schema is not second_schema
    container.connections.disconnect()


def test_foreign_keys_and_relationships_discovered(engine):
    schema = discover_schema(engine, "company_db")
    fks = {(f.columns[0], f.referred_table) for f in schema.get_table("employees").foreign_keys}
    assert ("department_id", "departments") in fks and ("manager_id", "employees") in fks
    rels = {(r.from_table, r.to_table) for r in schema.relationships}
    assert ("employee_projects", "projects") in rels and ("salaries", "employees") in rels
    assert any(r.describe() == "employees.department_id -> departments.department_id" for r in schema.relationships)


def test_indexes_and_sample_values(engine):
    schema = discover_schema(engine, "company_db", sample_values=True)
    index_cols = [tuple(i.columns) for i in schema.get_table("employees").indexes]
    assert ("department_id",) in index_cols
    dept = {c.name: c for c in schema.get_table("departments").columns}
    assert "IT" in dept["department_name"].sample_values
    no_samples = discover_schema(engine, "company_db", sample_values=False)
    assert all(not c.sample_values for t in no_samples.tables for c in t.columns)


def test_executor_returns_json_safe_rows_and_columns(engine):
    res = execute_readonly(engine, "SELECT department_name, annual_budget FROM departments ORDER BY department_id", max_rows=100, timeout_seconds=5)
    assert res.columns == ["department_name", "annual_budget"]
    assert res.rows[0][0] == "IT" and not res.truncated


def test_executor_truncates_to_max_rows(engine):
    res = execute_readonly(engine, "SELECT employee_id FROM employees", max_rows=5, timeout_seconds=5)
    assert len(res.rows) == 5 and res.truncated


def test_executor_keeps_percent_and_colon_literals_intact(engine):
    res = execute_readonly(engine, "SELECT COUNT(*) FROM employees WHERE employee_name LIKE '%a%' OR email LIKE '%:%'", max_rows=10, timeout_seconds=5)
    assert res.rows[0][0] >= 0


def test_executor_bound_parameters(engine):
    res = execute_readonly(engine, "SELECT employee_name FROM employees WHERE salary > :min_salary", max_rows=100, timeout_seconds=5, params={"min_salary": 100000})
    assert all(isinstance(r[0], str) for r in res.rows)


def test_executor_reports_database_errors_without_crashing(engine):
    with pytest.raises(QueryExecutionError):
        execute_readonly(engine, "SELECT * FROM table_that_does_not_exist", max_rows=10, timeout_seconds=5)


def test_explain_plan_rows(engine):
    plan = explain_query(engine, "SELECT * FROM employees WHERE department_id = 1")
    assert plan and isinstance(plan[0], dict)


def test_connection_manager_requires_connection():
    from app.config import Settings

    manager = ConnectionManager(Settings())
    assert not manager.is_connected
    with pytest.raises(DatabaseNotConnectedError):
        manager.require()


def test_unreachable_server_gives_friendly_error_without_password():
    from app.config import Settings

    manager = ConnectionManager(Settings(db_connect_timeout=2))
    req = ConnectionRequest(host="127.0.0.1", port=1, username="u", password=SecretStr("super-secret-pw"), database="x", connect_timeout=2)
    with pytest.raises(DatabaseConnectionError) as exc:
        manager.test(req)
    assert "super-secret-pw" not in exc.value.message
    assert not manager.is_connected


# ---- integration tests (need a real MySQL; skipped otherwise) ----
def _mysql_params():
    host = os.environ.get("TEST_MYSQL_HOST")
    if not host:
        return None
    return dict(
        host=host, port=int(os.environ.get("TEST_MYSQL_PORT", "3306")), username=os.environ.get("TEST_MYSQL_USER", "root"),
        password=SecretStr(os.environ.get("TEST_MYSQL_PASSWORD", "")), database=os.environ.get("TEST_MYSQL_DB", "company_db"),
    )


mysql_required = pytest.mark.skipif(_mysql_params() is None, reason="set TEST_MYSQL_HOST (and friends) to run MySQL integration tests")


@pytest.mark.integration
@mysql_required
def test_mysql_successful_connection_and_schema():
    from app.config import Settings

    manager = ConnectionManager(Settings())
    active = manager.connect(ConnectionRequest(**_mysql_params()))
    schema = discover_schema(active.engine, active.database)
    assert "employees" in schema.table_names()
    assert any(r.to_table == "departments" for r in schema.relationships)
    manager.disconnect()


@pytest.mark.integration
@mysql_required
def test_mysql_invalid_credentials_and_missing_database():
    from app.config import Settings

    manager = ConnectionManager(Settings())
    bad_pw = {**_mysql_params(), "password": SecretStr("definitely-wrong-password")}
    with pytest.raises(DatabaseConnectionError) as exc:
        manager.test(ConnectionRequest(**bad_pw))
    assert "definitely-wrong-password" not in exc.value.message
    with pytest.raises(DatabaseConnectionError):
        manager.test(ConnectionRequest(**{**_mysql_params(), "database": "no_such_database_xyz"}))


@pytest.mark.integration
@mysql_required
def test_mysql_readonly_transaction_blocks_writes():
    """Even a write that bypassed validation fails inside the executor's READ ONLY transaction."""
    from app.config import Settings

    manager = ConnectionManager(Settings())
    active = manager.connect(ConnectionRequest(**_mysql_params()))
    with pytest.raises(QueryExecutionError):
        execute_readonly(active.engine, "UPDATE departments SET location = 'x' WHERE department_id = -1", max_rows=1, timeout_seconds=5)
    manager.disconnect()
