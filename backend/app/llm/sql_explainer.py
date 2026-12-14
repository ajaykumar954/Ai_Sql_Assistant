"""Beginner-friendly SQL explanations: deterministic AST walkthrough + optional LLM summary."""
from __future__ import annotations

import logging
from typing import List, Optional

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.core.exceptions import AppError
from app.llm.ollama_client import OllamaClient
from app.llm.sql_generator import load_prompt, render_template
from app.schemas.database import SchemaInfo
from app.schemas.sql import ExplanationOut

logger = logging.getLogger(__name__)
_AGG_WORDS = {exp.Count: "counts rows", exp.Sum: "adds up", exp.Avg: "averages", exp.Min: "finds the smallest", exp.Max: "finds the largest"}


def _sql(node: exp.Expression) -> str:
    return node.sql(dialect="mysql", comments=False)


def _arg(node: exp.Expression, *keys: str):
    for key in keys:
        value = node.args.get(key)
        if value:
            return value
    return None


def _describe_projection(e: exp.Expression) -> str:
    alias = e.alias if isinstance(e, exp.Alias) else ""
    inner = e.this if isinstance(e, exp.Alias) else e
    if isinstance(inner, exp.Star) or (isinstance(inner, exp.Column) and inner.is_star):
        text = "every column"
    elif isinstance(inner, exp.AggFunc) and type(inner) in _AGG_WORDS:
        text = f"{_AGG_WORDS[type(inner)]} using {_sql(inner)}"
    else:
        text = _sql(inner)
    return f"{text} (shown as {alias})" if alias else text


def _explain_select(sel: exp.Select, steps: List[str], prefix: str = "") -> None:
    cte = _arg(sel, "with", "with_")
    if cte is not None:
        names = ", ".join(c.alias for c in cte.expressions if c.alias)
        steps.append(f"{prefix}WITH defines temporary named results first: {names}. The main query can then use them like tables.")
    distinct = sel.args.get("distinct")
    projections = ", ".join(_describe_projection(e) for e in sel.expressions)
    steps.append(f"{prefix}SELECT{' DISTINCT' if distinct else ''} chooses what to show: {projections}." + (" DISTINCT removes duplicate rows." if distinct else ""))
    frm = _arg(sel, "from_", "from")
    if frm is not None:
        steps.append(f"{prefix}FROM {_sql(frm.this)} says where the rows come from.")
    for join in sel.args.get("joins") or []:
        kind = " ".join(str(join.args.get(k)) for k in ("side", "kind") if join.args.get(k)).strip() or "INNER"
        on = join.args.get("on")
        cond = f" matching rows where {_sql(on)}" if on is not None else ""
        steps.append(f"{prefix}{kind} JOIN adds {_sql(join.this)}{cond}.")
    where = _arg(sel, "where")
    if where is not None:
        steps.append(f"{prefix}WHERE keeps only rows that satisfy: {_sql(where.this)}.")
    group = _arg(sel, "group")
    if group is not None:
        cols = ", ".join(_sql(g) for g in group.expressions)
        steps.append(f"{prefix}GROUP BY puts rows with the same {cols} together so totals/averages are calculated per group.")
    having = _arg(sel, "having")
    if having is not None:
        steps.append(f"{prefix}HAVING filters the groups after they are calculated: {_sql(having.this)}.")
    windows = list(sel.find_all(exp.Window))
    if windows:
        steps.append(f"{prefix}A window function ({_sql(windows[0])[:80]}) calculates a value across related rows without collapsing them.")
    order = _arg(sel, "order")
    if order is not None:
        parts = []
        for o in order.expressions:
            direction = "highest to lowest" if o.args.get("desc") else "lowest to highest"
            parts.append(f"{_sql(o.this)} ({direction})")
        steps.append(f"{prefix}ORDER BY sorts the result by " + ", ".join(parts) + ".")
    limit = _arg(sel, "limit")
    if limit is not None:
        steps.append(f"{prefix}LIMIT restricts the result to {_sql(limit.expression)} rows.")
    nested = [s for s in sel.find_all(exp.Subquery) if s is not sel]
    if nested:
        steps.append(f"{prefix}The query contains {len(nested)} subquer{'y' if len(nested) == 1 else 'ies'} (a query inside a query) used to compute values for the outer query.")


def explain_steps(sql: str) -> List[str]:
    try:
        ast = sqlglot.parse_one(sql, read="mysql")
    except SqlglotError:
        return ["The SQL could not be parsed, so no explanation is available."]
    steps: List[str] = []
    if isinstance(ast, exp.Select):
        _explain_select(ast, steps)
    elif isinstance(ast, exp.Subquery) and isinstance(ast.this, exp.Select):
        _explain_select(ast.this, steps)
    elif isinstance(ast, exp.Union) or ast.__class__.__name__ in {"Except", "Intersect", "SetOperation"}:
        op = ast.__class__.__name__.upper()
        steps.append(f"{op} combines the results of two queries into one result.")
        for label, side in (("First query", getattr(ast, "left", None)), ("Second query", getattr(ast, "right", None))):
            if isinstance(side, exp.Select):
                steps.append(f"{label}:")
                _explain_select(side, steps, prefix="  ")
    elif isinstance(ast, exp.Insert):
        target = _sql(ast.this) if ast.this else "the target table"
        steps.append(f"INSERT INTO adds new record(s) into {target}.")
        if ast.expression is not None:
            steps.append(f"The inserted values come from: {_sql(ast.expression)}.")
    elif isinstance(ast, exp.Update):
        target = _sql(ast.this) if ast.this else "the target table"
        assigns = ", ".join(_sql(e) for e in ast.expressions)
        steps.append(f"UPDATE modifies existing row(s) in {target} by setting: {assigns}.")
        where = _arg(ast, "where")
        if where is not None:
            steps.append(f"WHERE limits the update to rows matching: {_sql(where.this)}.")
        else:
            steps.append("Warning: no WHERE clause is present, so every row in the table will be updated.")
    elif isinstance(ast, exp.Delete):
        target = _sql(ast.this) if ast.this else "the target table"
        steps.append(f"DELETE FROM removes row(s) from {target}.")
        where = _arg(ast, "where")
        if where is not None:
            steps.append(f"WHERE limits deletion to rows matching: {_sql(where.this)}.")
        else:
            steps.append("Warning: no WHERE clause is present, so every row in the table will be deleted.")
    elif isinstance(ast, exp.Create):
        kind = str(ast.args.get("kind") or "TABLE").upper()
        target = _sql(ast.this) if ast.this else f"a new {kind.lower()}"
        steps.append(f"CREATE {kind} creates a new {kind.lower()} structure: {target}.")
    elif isinstance(ast, exp.Alter):
        target = _sql(ast.this) if ast.this else "the table"
        actions = ", ".join(_sql(a) for a in (ast.args.get("actions") or []))
        steps.append(f"ALTER TABLE modifies the structure of {target}" + (f": {actions}." if actions else "."))
    elif isinstance(ast, exp.Drop):
        kind = str(ast.args.get("kind") or "TABLE").upper()
        target = _sql(ast.this) if ast.this else _sql(ast)
        steps.append(f"DROP {kind} permanently deletes {target}.")
    elif isinstance(ast, exp.TruncateTable):
        target = ", ".join(_sql(e) for e in (ast.expressions or [])) or (_sql(ast.this) if ast.this else "the table")
        steps.append(f"TRUNCATE TABLE quickly removes all rows from {target} while keeping the table structure.")
    else:
        steps.append("This is a read-only query that returns data without changing anything.")
    return steps


class SQLExplainer:
    def __init__(self, llm: Optional[OllamaClient] = None):
        self._llm = llm
        self._template = load_prompt("sql_explanation.txt")

    def explain(self, sql: str, schema: Optional[SchemaInfo] = None, use_llm: bool = False, table_texts: str = "") -> ExplanationOut:
        steps = explain_steps(sql)
        summary: Optional[str] = None
        if use_llm and self._llm is not None:
            prompt = render_template(self._template, {"schema_context": table_texts or "(not provided)", "sql": sql})
            try:
                summary = self._llm.generate("You explain SQL to beginners.", prompt, json_mode=False) or None
            except AppError as exc:  # the deterministic steps are still returned
                logger.info("LLM explanation unavailable: %s", exc.code)
        return ExplanationOut(summary=summary, steps=steps)
