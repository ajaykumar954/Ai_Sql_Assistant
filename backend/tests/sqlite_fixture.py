"""Builds a SQLite twin of company_db (same tables/columns, data loaded from database/sample_data.sql).

SQLite is used only so tests can run without a MySQL server; MySQL-specific behaviour
(read-only transactions, MAX_EXECUTION_TIME, SHOW GRANTS) is covered by the integration tests instead.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.pool import StaticPool

ROOT = Path(__file__).resolve().parents[2]

DDL = """
CREATE TABLE departments (
    department_id INTEGER PRIMARY KEY AUTOINCREMENT,
    department_name VARCHAR(100) NOT NULL UNIQUE,
    location VARCHAR(100) NOT NULL,
    annual_budget DECIMAL(12,2) NOT NULL
);
CREATE TABLE employees (
    employee_id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_name VARCHAR(100) NOT NULL,
    email VARCHAR(150) NOT NULL UNIQUE,
    job_title VARCHAR(100) NOT NULL,
    salary DECIMAL(10,2) NOT NULL,
    hire_date DATE NOT NULL,
    department_id INTEGER NOT NULL REFERENCES departments(department_id),
    manager_id INTEGER NULL REFERENCES employees(employee_id)
);
CREATE INDEX idx_employees_department ON employees(department_id);
CREATE INDEX idx_employees_salary ON employees(salary);
CREATE TABLE projects (
    project_id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_name VARCHAR(150) NOT NULL,
    department_id INTEGER NOT NULL REFERENCES departments(department_id),
    start_date DATE NOT NULL,
    end_date DATE NULL,
    budget DECIMAL(12,2) NOT NULL,
    status VARCHAR(20) NOT NULL
);
CREATE TABLE employee_projects (
    employee_id INTEGER NOT NULL REFERENCES employees(employee_id),
    project_id INTEGER NOT NULL REFERENCES projects(project_id),
    role_on_project VARCHAR(80) NOT NULL,
    hours_allocated INTEGER NOT NULL,
    assigned_date DATE NOT NULL,
    PRIMARY KEY (employee_id, project_id)
);
CREATE TABLE salaries (
    salary_id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_id INTEGER NOT NULL REFERENCES employees(employee_id),
    salary_amount DECIMAL(10,2) NOT NULL,
    effective_from DATE NOT NULL,
    effective_to DATE NULL,
    change_reason VARCHAR(100) NOT NULL
);
CREATE INDEX idx_salaries_employee_date ON salaries(employee_id, effective_from);
"""


def sample_inserts() -> str:
    text = (ROOT / "database" / "sample_data.sql").read_text(encoding="utf-8")
    return re.sub(r"^\s*(--.*|USE\s+\w+;)\s*$", "", text, flags=re.M)


def build_sqlite_engine() -> Engine:
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _fk(dbapi_conn, _):  # noqa: ANN001
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    raw = engine.raw_connection()
    try:
        raw.executescript(DDL)
        raw.executescript(sample_inserts())
        raw.commit()
    finally:
        raw.close()
    return engine
