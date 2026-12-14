"""AST-based SQL validation & literal parameterization (SQLGlot, MySQL dialect).

Security model (defense in depth):
  1. Database level: separate read-only (SELECT-only) and least-privilege write accounts.
  2. Role-based access control: readonly | editor | admin restricts permitted AST root types.
  3. This module: parse with SQLGlot, accept exactly ONE statement, inspect the whole AST tree
     (CTEs, subqueries, set operations, DML/DDL) and reject side-effect / multi-statement / cross-db constructs.
  4. The SQL that is executed is regenerated from the validated AST (comments stripped), then re-parsed and
     re-validated, so what runs is exactly what was inspected.
  5. DML/WHERE literals can be parameterized into bound parameters before execution.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.core.security import READ_OPERATIONS
from app.schemas.database import SchemaInfo

MAX_SQL_LENGTH = 20000
DIALECT = "mysql"

# Node types that can NEVER appear anywhere in an accepted statement (even in write mode).
_ALWAYS_FORBIDDEN_NODE_NAMES = (
    "Merge", "Command", "Into", "Set", "SetItem", "Use",
    "Grant", "Revoke", "Lock", "LoadData", "Transaction", "Commit", "Rollback",
    "Pragma", "Describe", "Kill", "Copy", "Declare", "Analyze", "Refresh", "Comment",
    "Attach", "Detach", "Cache", "Uncache", "Show", "Execute", "Call", "Rename", "RenameTable", "Return",
)
_ALWAYS_FORBIDDEN_NODES = tuple(c for n in _ALWAYS_FORBIDDEN_NODE_NAMES if isinstance(c := getattr(exp, n, None), type))

# Write/DDL nodes: never allowed inside subqueries/CTEs or in read-only mode; only permitted as the root when authorized.
_WRITE_NODE_NAMES = ("Insert", "Update", "Delete", "Create", "Alter", "AlterTable", "AlterColumn", "Drop", "TruncateTable")
_WRITE_NODES = tuple(c for n in _WRITE_NODE_NAMES if isinstance(c := getattr(exp, n, None), type))

_SET_OPERATIONS = tuple(
    c for c in (getattr(exp, "SetOperation", None), getattr(exp, "Union", None),
                getattr(exp, "Except", None), getattr(exp, "Intersect", None)) if isinstance(c, type)
)
_READ_ROOTS = (exp.Select, exp.Subquery) + _SET_OPERATIONS

# Functions with side effects, locking behaviour, file access or deliberate slowness.
_FORBIDDEN_FUNCTIONS = {
    "SLEEP", "BENCHMARK", "LOAD_FILE", "GET_LOCK", "RELEASE_LOCK", "RELEASE_ALL_LOCKS", "IS_FREE_LOCK",
    "IS_USED_LOCK", "SYS_EXEC", "SYS_EVAL", "MASTER_POS_WAIT", "SOURCE_POS_WAIT", "WAIT_FOR_EXECUTED_GTID_SET",
    "WAIT_UNTIL_SQL_THREAD_AFTER_GTIDS", "SET_VAR", "LAST_INSERT_ID_SET",
}
_EXEC_COMMENT_RE = re.compile(r"/\*!|/\*M!|/\*\+")  # executable / hint comments are never accepted
_SYSTEM_SCHEMAS = {"mysql", "information_schema", "performance_schema", "sys"}


@dataclass
class ValidationResult:
    is_valid: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    schema_issues: List[str] = field(default_factory=list)
    normalized_sql: Optional[str] = None
    statement_type: Optional[str] = None
    operation_category: str = "read"  # read | write | ddl
    requires_confirmation: bool = False
    risk_level: str = "low"  # low | medium | high
    tables: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "is_valid": self.is_valid,
            "errors": self.errors,
            "warnings": self.warnings,
            "schema_issues": self.schema_issues,
            "normalized_sql": self.normalized_sql,
            "statement_type": self.statement_type,
            "operation_category": self.operation_category,
            "requires_confirmation": self.requires_confirmation,
            "risk_level": self.risk_level,
            "tables": self.tables,
        }


def _func_name(node: exp.Expression) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.this).upper()
    try:
        return node.sql_name().upper()
    except Exception:  # noqa: BLE001
        return type(node).__name__.upper()


def _cte_names(ast: exp.Expression) -> Set[str]:
    return {c.alias.lower() for c in ast.find_all(exp.CTE) if c.alias}


def _classify_root(ast: exp.Expression) -> Tuple[Optional[str], str, bool]:
    """Return (statement_type, operation_category, is_supported_shape)."""
    if isinstance(ast, _READ_ROOTS):
        if isinstance(ast, exp.Select):
            st = "WITH" if (ast.args.get("with") or ast.args.get("with_")) else "SELECT"
        elif isinstance(ast, exp.Subquery):
            st = "SELECT"
        else:
            st = type(ast).__name__.upper()
            if st not in {"UNION", "INTERSECT", "EXCEPT"}:
                st = "UNION"
        return st, "read", True
    if isinstance(ast, exp.Insert):
        return "INSERT", "write", True
    if isinstance(ast, exp.Update):
        return "UPDATE", "write", True
    if isinstance(ast, exp.Delete):
        return "DELETE", "write", True
    if isinstance(ast, exp.Create):
        kind = str(ast.args.get("kind") or "").upper()
        if kind not in {"TABLE", "INDEX", "VIEW"}:
            return f"CREATE {kind}".strip(), "ddl", False
        return "CREATE", "ddl", True
    if isinstance(ast, exp.Alter):
        kind = str(ast.args.get("kind") or "").upper()
        if kind and kind != "TABLE":
            return f"ALTER {kind}".strip(), "ddl", False
        return "ALTER", "ddl", True
    if isinstance(ast, exp.Drop):
        kind = str(ast.args.get("kind") or "").upper()
        if kind and kind not in {"TABLE", "INDEX", "VIEW"}:
            return f"DROP {kind}".strip(), "ddl", False
        return "DROP", "ddl", True
    if isinstance(ast, exp.TruncateTable):
        return "TRUNCATE", "ddl", True
    return type(ast).__name__.upper(), "read", False


def _inspect_tree(
    ast: exp.Expression,
    errors: List[str],
    allowed_database: Optional[str],
    allow_placeholders: bool,
    allow_root_write: bool,
) -> None:
    """Recursively inspect every node (CTEs, subqueries, set operations, DML/DDL)."""
    seen: Set[str] = set()

    def add(msg: str) -> None:
        if msg not in seen:
            seen.add(msg)
            errors.append(msg)

    for node in ast.find_all(exp.Expression):
        if _ALWAYS_FORBIDDEN_NODES and isinstance(node, _ALWAYS_FORBIDDEN_NODES):
            add(f"Statement type or clause not allowed: {type(node).__name__.upper()}.")
        elif _WRITE_NODES and isinstance(node, _WRITE_NODES):
            # Only the root statement itself may be an authorized write/DDL node (never nested inside a subquery/CTE).
            if not (allow_root_write and node is ast):
                add(f"Statement type or clause not allowed: {type(node).__name__.upper()} (only authorized top-level operations are permitted).")
        elif isinstance(node, (exp.Parameter, exp.SessionParameter)):
            add("User/session variables (@var, @@var) are not allowed.")
        elif isinstance(node, exp.Placeholder) and not allow_placeholders:
            add("Bind placeholders are not allowed here.")
        elif isinstance(node, exp.Func):
            name = _func_name(node)
            if name in _FORBIDDEN_FUNCTIONS:
                add(f"Function not allowed: {name}().")
        if isinstance(node, (exp.Table, exp.Column)) and node.db:
            db_low = node.db.lower()
            if db_low in _SYSTEM_SCHEMAS or allowed_database is None or db_low != allowed_database.lower():
                add(f"Cross-database access is not allowed (referenced schema '{node.db}').")


def _check_root(
    ast: exp.Expression,
    errors: List[str],
    *,
    allow_write: bool,
    allowed_operations: Optional[Set[str]],
) -> Tuple[Optional[str], str]:
    st, category, supported = _classify_root(ast)
    if not supported:
        if not allow_write:
            errors.append(f"Only SELECT statements are allowed (got {st}).")
        else:
            errors.append(f"Unsupported or disallowed statement type: {st}.")
        return st, category

    if not allow_write:
        if category != "read":
            errors.append(f"Only SELECT statements are allowed (got {st}).")
        return st, category

    permitted = {op.upper() for op in (allowed_operations or READ_OPERATIONS)}
    # Treat WITH / UNION / SUBQUERY as covered when SELECT or that specific op is permitted.
    if category == "read":
        if st not in permitted and "SELECT" not in permitted:
            errors.append(f"Operation '{st}' is not permitted for your role.")
    elif st not in permitted:
        errors.append(f"Operation '{st}' is not permitted for your role (permitted: {', '.join(sorted(permitted))}).")
    return st, category


def _parse_single(sql: str, errors: List[str]) -> Optional[exp.Expression]:
    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECT) if s is not None]
    except SqlglotError as exc:
        first_line = str(exc).splitlines()[0][:200] if str(exc) else "invalid SQL"
        errors.append(f"SQL syntax error: {first_line}")
        return None
    if not statements:
        errors.append("The SQL statement is empty.")
        return None
    if len(statements) > 1:
        errors.append("Multiple SQL statements are not allowed; submit exactly one statement.")
        return None
    return statements[0]


def _apply_row_limit(ast: exp.Expression, max_rows: Optional[int], warnings: List[str]) -> exp.Expression:
    if not max_rows or not isinstance(ast, exp.Select):
        return ast
    limit = ast.args.get("limit")
    current: Optional[int] = None
    if limit is not None:
        try:
            current = int(limit.expression.name)
        except (AttributeError, TypeError, ValueError):
            current = None
    if current is None or current > max_rows:
        ast = ast.limit(max_rows, copy=False)
        warnings.append(f"A LIMIT of {max_rows} rows was applied to protect the server.")
    return ast


def check_schema_references(ast: exp.Expression, schema: SchemaInfo) -> List[str]:
    """Verify tables/columns exist in the discovered schema (guards against hallucinated names)."""
    issues: List[str] = []
    ctes = _cte_names(ast)
    alias_map: Dict[str, Set[str]] = {}
    real_tables: Set[str] = set()

    # For CREATE TABLE / CREATE VIEW, the newly created object itself does not exist in schema yet.
    created_obj: Optional[str] = None
    create_kind = str(ast.args.get("kind") or "").upper() if isinstance(ast, exp.Create) else ""
    if isinstance(ast, exp.Create) and create_kind in {"TABLE", "VIEW"}:
        if isinstance(ast.this, exp.Table) and ast.this.name:
            created_obj = ast.this.name.lower()
        elif isinstance(ast.this, exp.Schema) and isinstance(ast.this.this, exp.Table) and ast.this.this.name:
            created_obj = ast.this.this.name.lower()

    for t in ast.find_all(exp.Table):
        name = t.name
        low = name.lower()
        if low in ctes or low == "dual" or not name:
            continue
        if created_obj and low == created_obj and t.parent in (ast, ast.this):
            continue
        info = schema.get_table(name)
        if info is None:
            known = ", ".join(schema.table_names()[:10])
            issues.append(f"Unknown table '{name}'. Available tables: {known}.")
            continue
        real_tables.add(info.name)
        alias_map.setdefault((t.alias or name).lower(), set()).add(info.name)
        alias_map.setdefault(name.lower(), set()).add(info.name)

    if isinstance(ast, exp.Create) and create_kind == "TABLE":
        # Do not validate newly defined ColumnDef columns against existing schema; foreign keys were checked above.
        return issues

    def table_has(table_name: str, column: str) -> bool:
        info = schema.get_table(table_name)
        return info is not None and any(c.name.lower() == column for c in info.columns)

    def available_cols(table_name: str) -> str:
        info = schema.get_table(table_name)
        return ", ".join(c.name for c in info.columns[:12]) if info else ""

    # Check INSERT target column list (SQLGlot stores them as Identifier children of Schema)
    if isinstance(ast, exp.Insert) and isinstance(ast.this, exp.Schema):
        target_tbl = ast.this.this
        if isinstance(target_tbl, exp.Table) and target_tbl.name:
            tinfo = schema.get_table(target_tbl.name)
            if tinfo is not None:
                for ident in ast.this.expressions:
                    if isinstance(ident, exp.Identifier) and not table_has(tinfo.name, ident.name.lower()):
                        issues.append(f"Unknown column '{tinfo.name}.{ident.name}'. Available columns: {available_cols(tinfo.name)}.")

    # Check ALTER TABLE column modifications (skip newly added columns in ADD COLUMN)
    if isinstance(ast, exp.Alter):
        return issues

    subquery_aliases = {s.alias.lower() for s in ast.find_all(exp.Subquery) if s.alias}
    has_virtual = bool(ctes or subquery_aliases)
    projection_aliases = {a.alias.lower() for a in ast.find_all(exp.Alias) if a.alias}

    reported: Set[str] = set()
    for col in ast.find_all(exp.Column):
        if col.is_star or not col.name:
            continue
        cname = col.name.lower()
        qualifier = (col.table or "").lower()
        if qualifier:
            if qualifier in alias_map:
                if not any(table_has(t, cname) for t in alias_map[qualifier]):
                    first_tbl = next(iter(alias_map[qualifier]))
                    msg = f"Unknown column '{col.table}.{col.name}'. Available columns in {first_tbl}: {available_cols(first_tbl)}."
                    if msg not in reported:
                        reported.add(msg)
                        issues.append(msg)
            elif qualifier in ctes or qualifier in subquery_aliases:
                continue
            else:
                msg = f"Unknown table or alias '{col.table}'."
                if msg not in reported:
                    reported.add(msg)
                    issues.append(msg)
        else:
            if cname in projection_aliases or has_virtual:
                continue
            if real_tables and not any(table_has(t, cname) for t in real_tables):
                cols_hint = "; ".join(f"{t}({available_cols(t)})" for t in sorted(real_tables)[:3])
                msg = f"Unknown column '{col.name}'. Available columns: {cols_hint}."
                if msg not in reported:
                    reported.add(msg)
                    issues.append(msg)
    return issues


def parameterize_sql(sql: str) -> Tuple[str, Dict[str, Any]]:
    """Extract literal values in DML (VALUES / SET / WHERE) and SELECT WHERE/HAVING into bound :p_N parameters."""
    try:
        ast = sqlglot.parse_one(sql, read=DIALECT)
    except SqlglotError:
        return sql, {}
    if isinstance(ast, (exp.Create, exp.Alter, exp.Drop, exp.TruncateTable)):
        return sql, {}

    params: Dict[str, Any] = {}
    counter = 0

    def _literal_value(lit: exp.Literal) -> Any:
        if lit.is_string:
            return str(lit.this)
        raw = str(lit.this)
        try:
            return int(raw) if "." not in raw and "e" not in raw.lower() else float(raw)
        except ValueError:
            return raw

    def _make_param(lit: exp.Literal) -> exp.Placeholder:
        nonlocal counter
        name = f"p_{counter}"
        counter += 1
        params[name] = _literal_value(lit)
        return exp.Placeholder(this=name)

    # 1. INSERT ... VALUES (...)
    for values_node in ast.find_all(exp.Values):
        for tup in values_node.expressions:
            if isinstance(tup, exp.Tuple):
                new_exprs = []
                for item in tup.expressions:
                    new_exprs.append(_make_param(item) if isinstance(item, exp.Literal) else item)
                tup.set("expressions", new_exprs)

    # 2. UPDATE ... SET col = literal
    if isinstance(ast, exp.Update):
        for eq in ast.expressions:
            if isinstance(eq, exp.EQ) and isinstance(eq.expression, exp.Literal):
                eq.set("expression", _make_param(eq.expression))

    # 3. WHERE / HAVING comparisons
    _CMP = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.Like)
    for clause in (*ast.find_all(exp.Where), *ast.find_all(exp.Having)):
        for cmp_node in clause.find_all(*_CMP):
            if isinstance(cmp_node.expression, exp.Literal):
                cmp_node.set("expression", _make_param(cmp_node.expression))
        for bet in clause.find_all(exp.Between):
            if isinstance(bet.args.get("low"), exp.Literal):
                bet.set("low", _make_param(bet.args["low"]))
            if isinstance(bet.args.get("high"), exp.Literal):
                bet.set("high", _make_param(bet.args["high"]))

    if not params:
        return sql, {}
    return ast.sql(dialect=DIALECT, comments=False), params


def _resolve_column_typo(col_name: str, candidate_tables: Set[str], schema: SchemaInfo) -> Optional[str]:
    """Return a single unambiguous matching column name on candidate_tables, or None."""
    low = col_name.lower()
    if len(low) < 2:
        return None
    all_cols: List[str] = []
    for tname in candidate_tables:
        tinfo = schema.get_table(tname)
        if tinfo:
            all_cols.extend(c.name for c in tinfo.columns)
    unique_cols = list(dict.fromkeys(all_cols))
    if not unique_cols:
        return None
    if any(c.lower() == low for c in unique_cols):
        return None  # already valid

    # 1. Unique prefix match (e.g. 'an' -> 'annual_budget')
    prefix_hits = [c for c in unique_cols if c.lower().startswith(low)]
    if len(prefix_hits) == 1:
        return prefix_hits[0]

    # 2. Common LLM shorthand like 'name' -> 'employee_name' / 'department_name'
    if low == "name":
        name_hits = [c for c in unique_cols if c.lower().endswith("_name")]
        if len(name_hits) == 1:
            return name_hits[0]

    # 3. High-similarity fuzzy match (single unambiguous winner)
    close = difflib.get_close_matches(low, [c.lower() for c in unique_cols], n=2, cutoff=0.78)
    if len(close) == 1:
        return next(c for c in unique_cols if c.lower() == close[0])
    return None


def repair_column_typos(sql: str, schema: SchemaInfo) -> Optional[str]:
    """Deterministically fix unambiguous column typos on known tables (e.g. T2.an -> T2.annual_budget)."""
    try:
        ast = sqlglot.parse_one(sql, read=DIALECT)
    except SqlglotError:
        return None

    ctes = _cte_names(ast)
    alias_map: Dict[str, Set[str]] = {}
    real_tables: Set[str] = set()
    for t in ast.find_all(exp.Table):
        name = t.name
        if not name or name.lower() in ctes or name.lower() == "dual":
            continue
        info = schema.get_table(name)
        if info is None:
            return None  # unknown table: never guess
        real_tables.add(info.name)
        alias_map.setdefault((t.alias or name).lower(), set()).add(info.name)
        alias_map.setdefault(name.lower(), set()).add(info.name)

    if not real_tables:
        return None

    changed = False
    for col in ast.find_all(exp.Column):
        if col.is_star or not col.name:
            continue
        qual = (col.table or "").lower()
        targets = alias_map.get(qual) if qual else real_tables
        if not targets:
            continue
        fixed = _resolve_column_typo(col.name, targets, schema)
        if fixed:
            col.set("this", exp.to_identifier(fixed))
            changed = True

    if not changed:
        return None
    return ast.sql(dialect=DIALECT, comments=False)


def validate_sql(
    sql: str,
    *,
    allowed_database: Optional[str] = None,
    schema: Optional[SchemaInfo] = None,
    max_rows: Optional[int] = None,
    allow_placeholders: bool = False,
    allow_write: bool = False,
    allowed_operations: Optional[Set[str]] = None,
) -> ValidationResult:
    """Validate one SQL string. `normalized_sql` is the only text that may be executed."""
    errors: List[str] = []
    warnings: List[str] = []
    if sql is None or not str(sql).strip():
        return ValidationResult(False, ["The SQL statement is empty."])
    sql = str(sql)
    if len(sql) > MAX_SQL_LENGTH:
        return ValidationResult(False, [f"SQL is too long (limit {MAX_SQL_LENGTH} characters)."])
    if "\x00" in sql:
        return ValidationResult(False, ["SQL contains NUL characters."])
    if _EXEC_COMMENT_RE.search(sql):
        return ValidationResult(False, ["Executable comments and optimizer hints (/*! ... */, /*+ ... */) are not allowed."])

    ast = _parse_single(sql, errors)
    if ast is None:
        return ValidationResult(False, errors)
    statement_type, category = _check_root(
        ast, errors, allow_write=allow_write, allowed_operations=allowed_operations
    )
    _inspect_tree(ast, errors, allowed_database, allow_placeholders, allow_root_write=allow_write)
    if errors:
        return ValidationResult(False, errors, statement_type=statement_type, operation_category=category)

    tables = sorted({t.name for t in ast.find_all(exp.Table) if t.name and t.name.lower() not in _cte_names(ast)})
    if category == "read":
        ast = _apply_row_limit(ast, max_rows, warnings)

    requires_confirmation = category in ("write", "ddl")
    risk_level = "low"
    if category == "write":
        risk_level = "medium"
        if isinstance(ast, (exp.Update, exp.Delete)) and ast.args.get("where") is None:
            risk_level = "high"
            warnings.append(
                f"{statement_type} without a WHERE clause affects every row in the target table. Review carefully before confirming."
            )
    elif category == "ddl":
        risk_level = "high" if statement_type in ("ALTER", "DROP", "TRUNCATE") else "medium"
        warnings.append(f"{statement_type} modifies database structure or empties table data. Review carefully before confirming.")

    try:
        normalized = ast.sql(dialect=DIALECT, comments=False)
    except Exception:  # noqa: BLE001
        return ValidationResult(False, ["Could not regenerate SQL from the parsed statement."])

    # Re-parse and re-inspect the exact text that would be executed.
    recheck_errors: List[str] = []
    again = _parse_single(normalized, recheck_errors)
    if again is not None:
        _check_root(again, recheck_errors, allow_write=allow_write, allowed_operations=allowed_operations)
        _inspect_tree(again, recheck_errors, allowed_database, allow_placeholders, allow_root_write=allow_write)
    if recheck_errors or again is None:
        return ValidationResult(False, ["Normalized SQL failed re-validation: " + "; ".join(recheck_errors or ["parse failure"])])

    issues: List[str] = check_schema_references(ast, schema) if schema is not None else []
    if category == "read" and re.search(r"\bselect\s+\*", normalized, re.I):
        warnings.append("SELECT * returns every column; list only the columns you need.")
    return ValidationResult(
        True,
        [],
        warnings,
        issues,
        normalized_sql=normalized,
        statement_type=statement_type,
        operation_category=category,
        requires_confirmation=requires_confirmation,
        risk_level=risk_level,
        tables=tables,
    )
