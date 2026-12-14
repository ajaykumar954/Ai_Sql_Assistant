"""Backend-side validation, RBAC, confirmation checks, parameterized execution, and audit history."""
from __future__ import annotations

import logging
import math
from typing import List, Optional

from app.config import Settings
from app.core.exceptions import (
    AppError,
    ConfirmationRequiredError,
    PermissionDeniedError,
    QueryExecutionError,
    SQLValidationError,
)
from app.core.security import ConfirmationStore, allowed_operations_for_role, normalize_role
from app.database.connection import ConnectionManager
from app.database.history_db import STATUS_FAILED, STATUS_REJECTED, STATUS_SUCCESS, HistoryDB
from app.database.query_executor import execute_readonly, execute_write, explain_query
from app.llm.sql_explainer import SQLExplainer
from app.llm.sql_optimizer import SQLOptimizer, analyze_plan, compare_plans, static_analysis
from app.llm.sql_validator import ValidationResult, parameterize_sql, validate_sql
from app.schemas.sql import (
    ExecuteRequest,
    ExecuteResponse,
    ExplainRequest,
    ExplanationOut,
    OptimizeRequest,
    OptimizeResponse,
    ValidationOut,
)
from app.services.database_service import DatabaseService

logger = logging.getLogger(__name__)


class QueryService:
    def __init__(
        self,
        settings: Settings,
        connections: ConnectionManager,
        db_service: DatabaseService,
        history: HistoryDB,
        explainer: SQLExplainer,
        optimizer: SQLOptimizer,
        confirmations: Optional[ConfirmationStore] = None,
    ):
        self._settings = settings
        self._connections = connections
        self._db = db_service
        self._history = history
        self._explainer = explainer
        self._optimizer = optimizer
        self._confirmations = confirmations or ConfirmationStore(settings.confirmation_ttl_seconds)

    def effective_role(self, requested_role: Optional[str] = None) -> str:
        if requested_role is None:
            return self._connections.role
        norm = normalize_role(requested_role)
        # Never let a request escalate above the active server-configured role unless write access is active
        server_role = self._connections.role
        rank = {"readonly": 0, "editor": 1, "admin": 2}
        if rank[norm] > rank[server_role]:
            raise PermissionDeniedError(
                f"Role '{norm}' exceeds the current session role '{server_role}'. Switch roles in Settings first."
            )
        return norm

    def issue_confirmation(self, normalized_sql: str, database: str, statement_type: str, role: str) -> str:
        return self._confirmations.issue(normalized_sql, database, statement_type, role)

    # ---- validation ----
    def _validate(self, sql: str, allow_placeholders: bool = False, role: Optional[str] = None) -> ValidationResult:
        active = self._connections.active
        schema = self._db.schema() if active else None
        eff_role = self.effective_role(role)
        allow_write = eff_role != "readonly"
        allowed_ops = allowed_operations_for_role(eff_role, allow_drop=self._settings.allow_drop_operations)
        return validate_sql(
            sql,
            allowed_database=active.database if active else None,
            schema=schema,
            max_rows=self._settings.max_rows,
            allow_placeholders=allow_placeholders,
            allow_write=allow_write,
            allowed_operations=allowed_ops,
        )

    def validate(self, sql: str, role: Optional[str] = None) -> ValidationOut:
        return ValidationOut(**self._validate(sql, allow_placeholders=True, role=role).to_dict())

    def _require_valid(self, sql: str, allow_placeholders: bool = False, role: Optional[str] = None) -> ValidationResult:
        result = self._validate(sql, allow_placeholders, role=role)
        if not result.is_valid or not result.normalized_sql:
            raise SQLValidationError("The SQL was rejected by the security validator.", details=result.errors)
        return result

    # ---- execution ----
    def execute(self, req: ExecuteRequest) -> ExecuteResponse:
        active = self._connections.require()
        eff_role = self.effective_role(req.role)
        result = self._validate(req.sql, allow_placeholders=bool(req.params), role=eff_role)
        if not result.is_valid or not result.normalized_sql:
            history_id = self._record(
                req,
                STATUS_REJECTED,
                error="; ".join(result.errors)[:500],
                statement_type=result.statement_type,
                operation_category=result.operation_category,
                user_role=eff_role,
            )
            raise SQLValidationError(
                "The SQL was rejected by the security validator.",
                details={"errors": result.errors, "history_id": history_id},
            )

        # Write / DDL path: enforce explicit confirmation + separate write account + parameterized values
        if result.requires_confirmation:
            if not req.confirmed:
                raise ConfirmationRequiredError(
                    f"Explicit user confirmation is required before executing a {result.statement_type} operation.",
                    details={
                        "requires_confirmation": True,
                        "statement_type": result.statement_type,
                        "operation_category": result.operation_category,
                        "risk_level": result.risk_level,
                        "normalized_sql": result.normalized_sql,
                    },
                )
            if req.confirmation_token is not None:
                ok = self._confirmations.verify_and_consume(
                    req.confirmation_token, result.normalized_sql, active.database, result.statement_type or ""
                )
                if not ok:
                    raise ConfirmationRequiredError(
                        "Invalid or expired confirmation token. Regenerate or re-confirm the SQL statement."
                    )

            write_engine, db_user = self._connections.engine_for_operation(result.operation_category)
            if req.params:
                exec_sql, exec_params = result.normalized_sql, req.params
            else:
                exec_sql, exec_params = parameterize_sql(result.normalized_sql)

            try:
                wres = execute_write(
                    write_engine,
                    exec_sql,
                    timeout_seconds=self._settings.query_timeout_seconds,
                    params=exec_params or None,
                )
            except AppError as exc:
                self._record(
                    req,
                    STATUS_FAILED,
                    error=exc.message[:500],
                    statement_type=result.statement_type,
                    operation_category=result.operation_category,
                    confirmed=True,
                    user_role=eff_role,
                    db_user=db_user,
                )
                raise

            schema_refreshed = False
            if result.operation_category == "ddl":
                try:
                    self._db.reindex(force=False)
                    schema_refreshed = True
                except Exception:  # noqa: BLE001
                    logger.exception("Schema refresh after DDL failed")

            history_id = self._record(
                req,
                STATUS_SUCCESS,
                duration_ms=wres.duration_ms,
                row_count=wres.affected_rows,
                affected_rows=wres.affected_rows,
                sql=result.normalized_sql,
                statement_type=result.statement_type,
                operation_category=result.operation_category,
                confirmed=True,
                user_role=eff_role,
                db_user=db_user,
            )
            verb = result.statement_type or "Operation"
            msg = (
                f"{verb} completed successfully."
                if result.operation_category == "ddl"
                else f"{verb} completed: {wres.affected_rows} row(s) affected."
            )
            return ExecuteResponse(
                columns=["status", "statement_type", "affected_rows"],
                rows=[["success", verb, wres.affected_rows]],
                row_count=1,
                total_rows=1,
                page=1,
                page_size=req.page_size,
                total_pages=1,
                truncated=False,
                duration_ms=wres.duration_ms,
                executed_sql=result.normalized_sql,
                statement_type=result.statement_type,
                operation_category=result.operation_category,
                affected_rows=wres.affected_rows,
                lastrowid=wres.lastrowid,
                message=msg,
                schema_refreshed=schema_refreshed,
                warnings=list(result.warnings) + list(result.schema_issues),
                history_id=history_id,
            )

        # Read-only SELECT path: always uses the read-only engine
        read_engine, db_user = self._connections.engine_for_operation("read")
        if req.params:
            exec_sql, exec_params = result.normalized_sql, req.params
        else:
            exec_sql, exec_params = parameterize_sql(result.normalized_sql)
        try:
            raw = execute_readonly(
                read_engine,
                exec_sql,
                max_rows=self._settings.max_rows,
                timeout_seconds=self._settings.query_timeout_seconds,
                params=exec_params or None,
            )
        except AppError as exc:
            self._record(
                req,
                STATUS_FAILED,
                error=exc.message[:500],
                statement_type=result.statement_type,
                operation_category="read",
                user_role=eff_role,
                db_user=db_user,
            )
            raise
        total = len(raw.rows)
        pages = max(1, math.ceil(total / req.page_size))
        page = min(req.page, pages)
        start = (page - 1) * req.page_size
        page_rows = raw.rows[start : start + req.page_size]
        history_id = self._record(
            req,
            STATUS_SUCCESS,
            duration_ms=raw.duration_ms,
            row_count=total,
            sql=req.sql,
            statement_type=result.statement_type,
            operation_category="read",
            user_role=eff_role,
            db_user=db_user,
        )
        warnings = list(result.warnings) + list(result.schema_issues)
        if raw.truncated:
            warnings.append(f"Results were truncated to the first {self._settings.max_rows} rows.")
        return ExecuteResponse(
            columns=raw.columns,
            rows=page_rows,
            row_count=len(page_rows),
            total_rows=total,
            page=page,
            page_size=req.page_size,
            total_pages=pages,
            truncated=raw.truncated,
            duration_ms=raw.duration_ms,
            executed_sql=result.normalized_sql,
            statement_type=result.statement_type,
            operation_category="read",
            warnings=warnings,
            history_id=history_id,
        )

    def _record(
        self,
        req: ExecuteRequest,
        status: str,
        *,
        error: Optional[str] = None,
        duration_ms: Optional[float] = None,
        row_count: Optional[int] = None,
        affected_rows: Optional[int] = None,
        sql: Optional[str] = None,
        statement_type: Optional[str] = None,
        operation_category: str = "read",
        confirmed: bool = False,
        user_role: Optional[str] = None,
        db_user: Optional[str] = None,
    ) -> Optional[int]:
        try:
            if req.history_id and self._history.get_query(req.history_id):
                self._history.update_query(
                    req.history_id,
                    status=status,
                    sql=sql or req.sql,
                    statement_type=statement_type,
                    operation_category=operation_category,
                    confirmed=confirmed,
                    user_role=user_role,
                    db_user=db_user,
                    affected_rows=affected_rows,
                    error=error,
                    duration_ms=duration_ms,
                    row_count=row_count,
                )
                return req.history_id
            active = self._connections.active
            return self._history.add_query(
                sql=sql or req.sql,
                status=status,
                question=req.question,
                session_id=req.session_id,
                database_name=active.database if active else None,
                statement_type=statement_type,
                operation_category=operation_category,
                confirmed=confirmed,
                user_role=user_role,
                db_user=db_user,
                affected_rows=affected_rows,
                error=error,
                duration_ms=duration_ms,
                row_count=row_count,
            )
        except Exception:  # noqa: BLE001 - history must never break query execution
            logger.exception("Could not record query history")
            return None

    # ---- explanation ----
    def explain(self, req: ExplainRequest) -> ExplanationOut:
        result = self._require_valid(req.sql, allow_placeholders=True)
        schema_text = ""
        if self._connections.active:
            schema = self._db.schema()
            schema_text = "\n\n".join(
                f"{t.name}: " + ", ".join(c.name for c in t.columns) for t in schema.tables if t.name in result.tables
            )
        return self._explainer.explain(result.normalized_sql or req.sql, use_llm=req.use_llm, table_texts=schema_text)

    # ---- optimisation ----
    def optimize(self, req: OptimizeRequest) -> OptimizeResponse:
        first = self._require_valid(req.sql, allow_placeholders=True)
        schema = self._db.schema() if self._connections.active else None
        issues, indexes = static_analysis(first.normalized_sql or req.sql, schema)
        plan: List[dict] = []
        plan_error: Optional[str] = None
        findings: List[str] = []
        comparison = None
        if self._connections.active:
            try:
                plan = explain_query(self._connections.engine, first.normalized_sql or req.sql)
                findings, _ = analyze_plan(plan)
                if req.compare_sql:
                    second = self._require_valid(req.compare_sql, allow_placeholders=True)
                    plan_b = explain_query(self._connections.engine, second.normalized_sql or req.compare_sql)
                    comparison = compare_plans(plan, plan_b)
            except QueryExecutionError as exc:
                plan_error = exc.message
        else:
            plan_error = "Connect a database to see the EXPLAIN plan."
        notes = None
        if req.use_llm:
            schema_text = ""
            notes = self._optimizer.llm_notes(
                first.normalized_sql or req.sql, [i.message for i in issues] + findings, plan, schema_text
            )
        return OptimizeResponse(
            issues=issues, index_suggestions=indexes, plan=plan, plan_findings=findings,
            plan_error=plan_error, comparison=comparison, llm_notes=notes,
        )
