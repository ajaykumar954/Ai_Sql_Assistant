"""SQL security tests: the validator must reject everything that is not one read-only SELECT."""
import pytest

from app.llm.sql_validator import validate_sql

DB = "company_db"

REJECTED = {
    "drop": "DROP TABLE employees",
    "delete": "DELETE FROM employees WHERE employee_id = 1",
    "update": "UPDATE employees SET salary = 1",
    "insert": "INSERT INTO departments (department_name, location, annual_budget) VALUES ('x', 'y', 1)",
    "multiple_statements": "SELECT 1; DROP TABLE employees",
    "multiple_selects": "SELECT 1; SELECT 2",
    "select_into_outfile": "SELECT * FROM employees INTO OUTFILE '/tmp/out.txt'",
    "select_into_var": "SELECT salary INTO @v FROM employees LIMIT 1",
    "destructive_cte": "WITH x AS (SELECT 1) DELETE FROM employees",
    "truncate": "TRUNCATE TABLE employees",
    "alter": "ALTER TABLE employees ADD COLUMN x INT",
    "create": "CREATE TABLE t (a INT)",
    "replace": "REPLACE INTO departments VALUES (1, 'a', 'b', 1)",
    "grant": "GRANT ALL ON *.* TO 'x'@'%'",
    "revoke": "REVOKE SELECT ON company_db.* FROM 'x'@'%'",
    "call": "CALL do_things()",
    "load_data": "LOAD DATA INFILE '/etc/passwd' INTO TABLE employees",
    "set": "SET @a = 1",
    "sleep": "SELECT SLEEP(10)",
    "benchmark": "SELECT BENCHMARK(100000000, MD5('a'))",
    "load_file": "SELECT LOAD_FILE('/etc/passwd')",
    "get_lock": "SELECT GET_LOCK('x', 10)",
    "for_update": "SELECT * FROM employees FOR UPDATE",
    "user_variable": "SELECT @x := 5",
    "system_variable": "SELECT @@version",
    "other_database": "SELECT * FROM mysql.user",
    "information_schema": "SELECT * FROM information_schema.tables",
    "exec_comment": "SELECT 1 /*!50000 UNION SELECT password FROM mysql.user */",
    "optimizer_hint": "SELECT /*+ MAX_EXECUTION_TIME(1) */ 1",
    "invalid_syntax": "SELEC * FRM employees",
    "empty": "",
    "whitespace": "   ",
    "show": "SHOW TABLES",
    "describe": "DESCRIBE employees",
    "use": "USE mysql",
}


@pytest.mark.parametrize("name", sorted(REJECTED))
def test_rejects_unsafe_sql(name):
    result = validate_sql(REJECTED[name], allowed_database=DB)
    assert result.is_valid is False, f"{name} was accepted: {result.normalized_sql}"
    assert result.errors
    assert result.normalized_sql is None


def test_rejects_non_string_and_oversized_input():
    assert not validate_sql(None).is_valid  # type: ignore[arg-type]
    assert not validate_sql("SELECT " + "1," * 20000 + "1").is_valid


ACCEPTED = {
    "simple": "SELECT employee_name, salary FROM employees",
    "star": "SELECT * FROM employees",
    "where": "SELECT employee_name FROM employees WHERE salary > 50000 AND hire_date >= '2022-01-01'",
    "join": "SELECT e.employee_name, d.department_name FROM employees e JOIN departments d ON e.department_id = d.department_id",
    "group_having": "SELECT department_id, COUNT(*) AS n FROM employees GROUP BY department_id HAVING COUNT(*) > 2 ORDER BY n DESC",
    "subquery": "SELECT employee_name FROM employees WHERE salary > (SELECT AVG(salary) FROM employees)",
    "cte": "WITH t AS (SELECT department_id, AVG(salary) AS a FROM employees GROUP BY department_id) SELECT department_id, a FROM t",
    "union": "SELECT employee_name FROM employees UNION SELECT department_name FROM departments",
    "window": "SELECT employee_name, RANK() OVER (PARTITION BY department_id ORDER BY salary DESC) AS r FROM employees",
    "trailing_semicolon": "SELECT COUNT(*) FROM employees;",
    "semicolon_in_string": "SELECT 'a;b' AS x",
    "comment": "SELECT employee_name FROM employees -- trailing comment",
    "qualified_own_db": "SELECT employee_name FROM company_db.employees",
}


@pytest.mark.parametrize("name", sorted(ACCEPTED))
def test_accepts_read_only_selects(name):
    result = validate_sql(ACCEPTED[name], allowed_database=DB)
    assert result.is_valid, result.errors
    assert result.normalized_sql
    assert "--" not in result.normalized_sql  # comments are stripped from what gets executed


def test_normalized_sql_is_what_gets_returned_and_is_single_statement():
    result = validate_sql("SELECT 1;", allowed_database=DB)
    assert result.is_valid
    assert ";" not in result.normalized_sql.rstrip(";")


@pytest.mark.parametrize("sql", [
    "SELECT table_name FROM information_schema.tables",
    "SELECT table_name FROM other_db.tables",
])
def test_system_and_other_schemas_remain_blocked(sql):
    result = validate_sql(sql, allowed_database=DB)
    assert not result.is_valid
    assert any("Cross-database" in error for error in result.errors)


def test_row_limit_is_enforced():
    r = validate_sql("SELECT * FROM employees", allowed_database=DB, max_rows=100)
    assert "LIMIT 100" in r.normalized_sql
    r = validate_sql("SELECT * FROM employees LIMIT 5", allowed_database=DB, max_rows=100)
    assert "LIMIT 5" in r.normalized_sql and "LIMIT 100" not in r.normalized_sql
    r = validate_sql("SELECT * FROM employees LIMIT 100000", allowed_database=DB, max_rows=100)
    assert "LIMIT 100" in r.normalized_sql and "100000" not in r.normalized_sql


def test_placeholders_only_when_allowed():
    sql = "SELECT * FROM employees WHERE salary > :min_salary"
    assert not validate_sql(sql, allowed_database=DB).is_valid
    assert validate_sql(sql, allowed_database=DB, allow_placeholders=True).is_valid


def test_schema_checks_flag_hallucinated_names(schema):
    bad_col = validate_sql("SELECT bogus_column FROM employees", allowed_database=DB, schema=schema)
    assert bad_col.is_valid and any("bogus_column" in i for i in bad_col.schema_issues)
    bad_table = validate_sql("SELECT * FROM ghosts", allowed_database=DB, schema=schema)
    assert any("ghosts" in i for i in bad_table.schema_issues)
    bad_qualified = validate_sql("SELECT e.nope FROM employees e", allowed_database=DB, schema=schema)
    assert any("nope" in i for i in bad_qualified.schema_issues)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT e.employee_name, d.department_name FROM employees e JOIN departments d ON e.department_id = d.department_id",
        "SELECT d.department_name, COUNT(*) AS n FROM employees e JOIN departments d ON e.department_id = d.department_id GROUP BY d.department_name ORDER BY n DESC",
        "SELECT employee_name, RANK() OVER (PARTITION BY department_id ORDER BY salary DESC) AS r FROM employees",
        "WITH t AS (SELECT department_id, AVG(salary) AS a FROM employees GROUP BY department_id) SELECT department_id, a FROM t",
        "SELECT e.employee_name, m.employee_name AS manager FROM employees e LEFT JOIN employees m ON e.manager_id = m.employee_id",
    ],
)
def test_valid_queries_have_no_schema_issues(sql, schema):
    result = validate_sql(sql, allowed_database=DB, schema=schema)
    assert result.is_valid, result.errors
    assert result.schema_issues == []
