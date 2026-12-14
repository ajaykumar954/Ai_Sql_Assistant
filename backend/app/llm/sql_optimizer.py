"""Optimisation assistant: static AST checks, index suggestions and EXPLAIN plan analysis.

Everything here is advisory. Nothing is executed except EXPLAIN on validated SELECT text,
and no DDL is ever run (CREATE INDEX statements are only returned as text).
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Set, Tuple

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.core.exceptions import AppError
from app.llm.ollama_client import OllamaClient
from app.llm.sql_generator import load_prompt, render_template
from app.schemas.database import SchemaInfo
from app.schemas.sql import OptimizationIssue

logger = logging.getLogger(__name__)
_COMPARISONS = (exp.EQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.In, exp.Between, exp.Like)


def _issue(sev: str, code: str, msg: str, fix: Optional[str] = None) -> OptimizationIssue:
    return OptimizationIssue(severity=sev, code=code, message=msg, suggestion=fix)


def _real_tables(ast: exp.Expression) -> List[exp.Table]:
    ctes = {c.alias.lower() for c in ast.find_all(exp.CTE) if c.alias}
    return [t for t in ast.find_all(exp.Table) if t.name and t.name.lower() not in ctes]


def static_analysis(sql: str, schema: Optional[SchemaInfo]) -> Tuple[List[OptimizationIssue], List[str]]:
    try:
        ast = sqlglot.parse_one(sql, read="mysql")
    except SqlglotError:
        return [_issue("warning", "unparsable", "The SQL could not be parsed for analysis.")], []
    issues: List[OptimizationIssue] = []
    where = ast.find(exp.Where)

    if any(isinstance(e, exp.Star) or (isinstance(e, exp.Column) and e.is_star) for s in ast.find_all(exp.Select) for e in s.expressions):
        issues.append(_issue("warning", "select_star", "SELECT * reads every column.", "List only the columns you need; this reduces I/O and lets covering indexes work."))
    if where is None and ast.find(exp.Limit) is None and not ast.find(exp.AggFunc):
        issues.append(_issue("warning", "no_filter", "No WHERE or LIMIT: the whole table is returned.", "Add a WHERE condition or a LIMIT."))
    if where is not None:
        for func in where.find_all(exp.Func):
            if isinstance(func, exp.AggFunc):
                continue
            if func.find(exp.Column) is not None and not isinstance(func, (exp.Column, exp.Literal)):
                issues.append(_issue("warning", "function_on_column", f"{type(func).__name__.upper()}() applied to a column in WHERE usually prevents index use.", "Compare the raw column against a range or constant instead (e.g. hire_date >= '2024-01-01' AND hire_date < '2025-01-01')."))
                break
        for like in where.find_all(exp.Like):
            pattern = like.expression
            if isinstance(pattern, exp.Literal) and pattern.is_string and pattern.name.startswith("%"):
                issues.append(_issue("warning", "leading_wildcard", "LIKE with a leading % cannot use a B-tree index.", "Anchor the pattern (LIKE 'abc%') or use a FULLTEXT index."))
                break
        if where.find(exp.Or):
            issues.append(_issue("info", "or_condition", "OR conditions can prevent index use.", "Consider IN (...) for one column, or UNION ALL of two indexed queries."))
    for in_expr in ast.find_all(exp.In):
        if in_expr.args.get("query") is not None:
            issues.append(_issue("info", "in_subquery", "IN (SELECT ...) subquery.", "A JOIN or EXISTS is often easier for the optimizer."))
            break
    for join in ast.find_all(exp.Join):
        if join.args.get("on") is None and not join.args.get("using"):
            issues.append(_issue("high", "cartesian_join", "A join without an ON condition produces a Cartesian product.", "Add an ON clause linking the tables through their keys."))
            break
    join_count = len(list(ast.find_all(exp.Join)))
    if join_count >= 4:
        issues.append(_issue("info", "many_joins", f"The query joins {join_count + 1} tables, which can be expensive.", "Check that every join column is indexed and drop tables you do not need."))
    if ast.find(exp.Order) and not ast.find(exp.Limit):
        issues.append(_issue("info", "order_without_limit", "ORDER BY without LIMIT sorts the full result.", "Add LIMIT if you only need the top rows."))
    if ast.args.get("distinct") and ast.find(exp.Group):
        issues.append(_issue("info", "distinct_group", "DISTINCT together with GROUP BY is usually redundant.", "Remove DISTINCT."))
    return issues, index_suggestions(ast, schema)


def index_suggestions(ast: exp.Expression, schema: Optional[SchemaInfo]) -> List[str]:
    if schema is None:
        return []
    tables = _real_tables(ast)
    alias_map: Dict[str, str] = {}
    for t in tables:
        info = schema.get_table(t.name)
        if info:
            alias_map[(t.alias or t.name).lower()] = info.name
            alias_map[t.name.lower()] = info.name
    distinct_tables = sorted(set(alias_map.values()))
    candidates: Set[Tuple[str, str]] = set()

    def consider(col: exp.Column) -> None:
        if col.is_star or not col.name:
            return
        name = col.name.lower()
        if col.table:
            target = alias_map.get(col.table.lower())
            targets = [target] if target else []
        elif len(distinct_tables) == 1:
            targets = distinct_tables
        else:
            targets = [t for t in distinct_tables if any(c.name.lower() == name for c in schema.get_table(t).columns)]
            targets = targets if len(targets) == 1 else []
        for t in targets:
            info = schema.get_table(t)
            if info and any(c.name.lower() == name for c in info.columns):
                candidates.add((info.name, next(c.name for c in info.columns if c.name.lower() == name)))

    for where in ast.find_all(exp.Where):
        for cmp_node in where.find_all(*_COMPARISONS):
            if isinstance(cmp_node, exp.Like):
                pat = cmp_node.expression
                if isinstance(pat, exp.Literal) and pat.name.startswith("%"):
                    continue
            if isinstance(cmp_node.this, exp.Column):
                consider(cmp_node.this)
    for join in ast.find_all(exp.Join):
        on = join.args.get("on")
        if on is not None:
            for col in on.find_all(exp.Column):
                consider(col)
    order = ast.find(exp.Order)
    if order is not None:
        for col in order.find_all(exp.Column):
            consider(col)

    suggestions = []
    for table, column in sorted(candidates):
        info = schema.get_table(table)
        leading = {ix.columns[0].lower() for ix in info.indexes if ix.columns}
        if info.primary_key:
            leading.add(info.primary_key[0].lower())
        if column.lower() not in leading:
            suggestions.append(f"CREATE INDEX idx_{table}_{column} ON {table} ({column});")
    return suggestions


def analyze_plan(plan: List[Dict[str, Any]]) -> Tuple[List[str], int]:
    findings: List[str] = []
    total = 0
    for row in plan:
        lowered = {str(k).lower(): v for k, v in row.items()}
        rows = lowered.get("rows")
        if isinstance(rows, (int, float)):
            total += int(rows)
        table = lowered.get("table") or "table"
        access = str(lowered.get("type") or "").upper()
        extra = str(lowered.get("extra") or "")
        detail = str(lowered.get("detail") or "")
        if access == "ALL":
            findings.append(f"Full table scan on {table} (~{rows} rows examined). An index on the filtered/joined column would help.")
        elif access == "INDEX":
            findings.append(f"Full index scan on {table} (~{rows} rows).")
        if "Using filesort" in extra:
            findings.append(f"{table}: filesort (sorting without an index).")
        if "Using temporary" in extra:
            findings.append(f"{table}: temporary table used (often from GROUP BY / DISTINCT).")
        if "Using join buffer" in extra:
            findings.append(f"{table}: join buffer used, which means no usable index on the join column.")
        if detail.upper().startswith("SCAN") and "INDEX" not in detail.upper():
            findings.append(f"Full scan: {detail}")
    return findings, total


def compare_plans(plan_a: List[Dict[str, Any]], plan_b: List[Dict[str, Any]]) -> Dict[str, Any]:
    _, rows_a = analyze_plan(plan_a)
    _, rows_b = analyze_plan(plan_b)
    if rows_a and rows_b:
        change = round((rows_b - rows_a) / rows_a * 100, 1)
        verdict = (
            f"The second query is estimated to examine {abs(change)}% {'fewer' if change < 0 else 'more'} rows."
            if change else "Both queries are estimated to examine the same number of rows."
        )
    else:
        verdict = "Row estimates were not available for a comparison."
    return {"first_estimated_rows": rows_a, "second_estimated_rows": rows_b, "verdict": verdict,
            "note": "Estimates come from EXPLAIN and are not measured run times."}


class SQLOptimizer:
    def __init__(self, llm: Optional[OllamaClient] = None):
        self._llm = llm
        self._template = load_prompt("optimization.txt")

    def llm_notes(self, sql: str, findings: List[str], plan: List[Dict[str, Any]], schema_text: str) -> Optional[str]:
        if self._llm is None:
            return None
        prompt = render_template(
            self._template,
            {"schema_context": schema_text or "(not provided)", "sql": sql,
             "findings": "\n".join(findings) or "(none)", "plan": json.dumps(plan)[:3000] or "(none)"},
        )
        try:
            return self._llm.generate("You review MySQL queries. Suggestions only.", prompt) or None
        except AppError as exc:
            logger.info("LLM optimisation notes unavailable: %s", exc.code)
            return None
