"""Conversational layer: follow-up handling, duplicate guards, streaming progress, confirmation tokens, and execution."""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from app.config import Settings
from app.core.exceptions import AppError, BadRequestError
from app.core.security import allowed_operations_for_role, validate_session_id
from app.database.history_db import STATUS_GENERATED, STATUS_REJECTED, HistoryDB
from app.llm.ollama_client import RequestCancelledError
from app.llm.sql_explainer import SQLExplainer
from app.llm.sql_generator import GenerationOutcome, SQLGenerator
from app.llm.sql_validator import validate_sql
from app.rag.retriever import RetrievedContext, name_mentioned
from app.schemas.chat import ChatHistoryResponse, ChatMessageOut, ChatRequest, ChatResponse
from app.schemas.sql import ExecuteRequest, ExplanationOut, GenerateRequest, GenerateResponse, SourceInfo, ValidationOut
from app.services.database_service import DatabaseService
from app.services.query_service import QueryService

logger = logging.getLogger(__name__)
_FOLLOWUP_RE = re.compile(
    r"^(now|and|also|then|but|only|just|those|them|these|that|it|same|instead|sort|order|limit|filter|exclude|include|"
    r"with|without|what about|how about|show only|and now)\b",
    re.I,
)
_DIRECT_SQL_RE = re.compile(
    r"^\s*(?:select\b.+\bfrom\b|select\s+\d|with\s+\w+\s+as\s*\(|insert\s+into\s+\w+|update\s+\w+\s+set\b|delete\s+from\s+\w+|"
    r"create\s+(?:table|index|view)\s+\w+|alter\s+table\s+\w+|drop\s+(?:table|index|view)\s+|truncate\s+table\s+)",
    re.I | re.S,
)


def looks_like_followup(question: str, schema=None) -> bool:
    """Heuristic: starts with a follow-up cue, or is very short and names no table of the schema."""
    if _FOLLOWUP_RE.match(question.strip()):
        return True
    if len(question.split()) <= 4:
        return not (schema is not None and any(name_mentioned(question, t.name) for t in schema.tables))
    return False


class ChatService:
    def __init__(
        self,
        settings: Settings,
        db_service: DatabaseService,
        generator: SQLGenerator,
        explainer: SQLExplainer,
        query_service: QueryService,
        history: HistoryDB,
        llm_model_getter,
    ):
        self._settings = settings
        self._db = db_service
        self._generator = generator
        self._explainer = explainer
        self._queries = query_service
        self._history = history
        self._model = llm_model_getter
        self._lock = threading.Lock()
        self._inflight: Set[Tuple[str, str]] = set()
        self._cancels: Dict[str, threading.Event] = {}

    def cancel_request(self, request_id: str) -> bool:
        with self._lock:
            ev = self._cancels.get(request_id)
        if ev is None:
            return False
        ev.set()
        return True

    def _register_request(
        self,
        session_id: Optional[str],
        question: str,
        request_id: Optional[str],
        cancel_event: Optional[threading.Event] = None,
    ) -> Tuple[Tuple[str, str], threading.Event]:
        key = (session_id or "_", re.sub(r"\s+", " ", question.strip().lower()))
        ev = cancel_event or threading.Event()
        with self._lock:
            if key in self._inflight:
                raise BadRequestError("An identical request is already running in this session.")
            self._inflight.add(key)
            if request_id:
                self._cancels[request_id] = ev
        return key, ev

    def _release_request(self, key: Tuple[str, str], request_id: Optional[str]) -> None:
        with self._lock:
            self._inflight.discard(key)
            if request_id:
                self._cancels.pop(request_id, None)

    # ---- conversation memory ----
    def _turns(self, session_id: str) -> List[Dict[str, str]]:
        """Previous (question, sql) pairs of this session only; old schema text is never carried over."""
        turns: List[Dict[str, str]] = []
        pending: Optional[str] = None
        for m in self._history.get_messages(session_id, limit=40):
            if m["role"] == "user":
                pending = m["content"]
            elif m["role"] == "assistant" and pending is not None and m.get("sql_text"):
                turns.append({"question": pending, "sql": m["sql_text"]})
                pending = None
        return turns[-self._settings.history_turns_in_prompt :] if self._settings.history_turns_in_prompt else []

    # ---- generation ----
    def generate(self, req: GenerateRequest) -> GenerateResponse:
        session_id = validate_session_id(req.session_id) if req.session_id else None
        key, ev = self._register_request(session_id, req.question, None)
        try:
            return self._generate(req.question, session_id, req.top_k, role=req.role, cancel_event=ev)
        finally:
            self._release_request(key, None)

    def _generate(
        self,
        question: str,
        session_id: Optional[str],
        top_k: Optional[int],
        *,
        role: Optional[str] = None,
        on_progress: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> GenerateResponse:
        started = time.perf_counter()
        eff_role = self._queries.effective_role(role)
        schema = self._db.schema()
        metadata = self._metadata_answer(question, schema)
        if metadata is not None:
            if on_progress is not None:
                on_progress("stage", {"stage": "schema_lookup", "label": "Answered from cached schema metadata"})
            return GenerateResponse(
                status="ok",
                question=question,
                reasoning=metadata["message"],
                metadata=metadata["data"],
                tables=metadata["tables"],
                model=self._model(),
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
                timings_ms={"schema_lookup": round((time.perf_counter() - started) * 1000, 2)},
            )
        turns = self._turns(session_id) if session_id else []
        retrieval_query = None
        if turns and looks_like_followup(question, schema):
            retrieval_query = f"{turns[-1]['question']} {question}"

        started = time.perf_counter()
        outcome: Optional[GenerationOutcome] = None
        if _DIRECT_SQL_RE.match(question):
            t_val = time.perf_counter()
            direct_val = validate_sql(
                question.strip(),
                allowed_database=schema.database,
                schema=schema,
                max_rows=self._settings.max_rows,
                allow_write=(eff_role != "readonly"),
                allowed_operations=allowed_operations_for_role(eff_role, allow_drop=self._settings.allow_drop_operations),
            )
            if direct_val.is_valid and direct_val.normalized_sql and not direct_val.schema_issues:
                if on_progress is not None:
                    on_progress("stage", {"stage": "validating", "label": "Validated direct SQL statement"})
                outcome = GenerationOutcome(
                    status="ok",
                    sql=direct_val.normalized_sql,
                    validation=direct_val,
                    reasoning="Validated your SQL statement directly.",
                    context=RetrievedContext(tables=direct_val.tables),
                    attempts=0,
                    timings_ms={"sql_validation": round((time.perf_counter() - t_val) * 1000, 2)},
                )

        if outcome is None:
            outcome = self._generator.generate(
                question,
                schema,
                turns,
                retrieval_query,
                top_k,
                role=eff_role,
                on_progress=on_progress,
                cancel_event=cancel_event,
                timeout_seconds=self._settings.request_timeout_seconds,
            )
        if outcome.status == "cancelled":
            raise RequestCancelledError("Request cancelled.")

        validation = ValidationOut(**outcome.validation.to_dict()) if outcome.validation else None
        explanation: Optional[ExplanationOut] = None
        if outcome.status == "ok" and outcome.validation and outcome.validation.normalized_sql:
            if on_progress is not None:
                on_progress("stage", {"stage": "explaining", "label": "Preparing plain-English SQL explanation…"})
            t_exp = time.perf_counter()
            explanation = self._explainer.explain(outcome.validation.normalized_sql)
            outcome.timings_ms["explanation"] = round((time.perf_counter() - t_exp) * 1000, 2)

        requires_confirmation = bool(outcome.status == "ok" and outcome.validation and outcome.validation.requires_confirmation)
        confirmation_token: Optional[str] = None
        statement_type = outcome.validation.statement_type if outcome.validation else None
        operation_category = outcome.validation.operation_category if outcome.validation else "read"
        risk_level = outcome.validation.risk_level if outcome.validation else "low"

        if requires_confirmation and outcome.validation and outcome.validation.normalized_sql:
            confirmation_token = self._queries.issue_confirmation(
                outcome.validation.normalized_sql,
                schema.database,
                statement_type or "",
                eff_role,
            )

        history_id: Optional[int] = None
        if outcome.sql:
            status = STATUS_GENERATED if outcome.status == "ok" else STATUS_REJECTED
            err = None if outcome.status == "ok" else "; ".join(outcome.validation.errors)[:500] if outcome.validation else outcome.message
            history_id = self._history.add_query(
                sql=outcome.sql,
                status=status,
                question=question,
                session_id=session_id,
                database_name=schema.database,
                statement_type=statement_type,
                operation_category=operation_category,
                confirmed=False,
                user_role=eff_role,
                error=err,
            )
        return GenerateResponse(
            status=outcome.status,  # type: ignore[arg-type]
            question=question,
            sql=outcome.sql,
            needs_clarification=outcome.status == "needs_clarification",
            clarification_question=outcome.clarification_question,
            reasoning=outcome.reasoning,
            validation=validation,
            explanation=explanation,
            sources=[SourceInfo(**s) for s in outcome.context.sources],
            tables=outcome.context.tables,
            model=self._model(),
            attempts=outcome.attempts,
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
            timings_ms=outcome.timings_ms,
            history_id=history_id,
            requires_confirmation=requires_confirmation,
            confirmation_token=confirmation_token,
            operation_category=operation_category,
            statement_type=statement_type,
            risk_level=risk_level,
            message=outcome.message,
        )

    @staticmethod
    def _metadata_answer(question, schema):
        """Answer basic schema questions from the connected Inspector snapshot, without SQL or RAG."""
        q = question.lower().strip()
        if _DIRECT_SQL_RE.match(question) or re.search(
            r"\b(select|insert|update|delete|create|alter|drop|truncate|add\s+column|drop\s+column|rename\s+column|modify\s+column|change\s+column)\b",
            q,
        ):
            return None
        names = sorted(schema.table_names())
        if re.search(r"\b(tables|table names)\b", q) and re.search(r"\b(show|list|what|which|available|all)\b", q):
            return {"message": f"Tables in {schema.database}: " + ", ".join(names), "tables": names,
                    "data": {"kind": "tables", "database": schema.database, "tables": names}}
        table = next((t for t in schema.tables if re.search(rf"(?<![\w]){re.escape(t.name.lower())}(?![\w])", q)), None)
        if table and re.search(r"\b(describe|columns?|fields?|structure|schema)\b", q):
            data = table.model_dump()
            return {"message": f"{table.name} has {len(table.columns)} columns.", "tables": [table.name],
                    "data": {"kind": "table", "database": schema.database, **data}}
        if re.search(r"\b(relationships?|foreign keys?|how .* relate|related tables)\b", q):
            rels = [r.model_dump() for r in schema.relationships]
            readable = [r.describe() for r in schema.relationships]
            return {"message": "Table relationships: " + ("; ".join(readable) if readable else "No foreign-key relationships were found."),
                    "tables": list(dict.fromkeys(n for r in schema.relationships for n in (r.from_table, r.to_table))),
                    "data": {"kind": "relationships", "database": schema.database, "relationships": rels}}
        if re.search(r"\b(columns?|fields?)\b", q) and not table:
            by_table = {t.name: [c.name for c in t.columns] for t in schema.tables}
            return {"message": "Columns by table: " + "; ".join(f"{name}: {', '.join(cols)}" for name, cols in by_table.items()),
                    "tables": names, "data": {"kind": "columns", "database": schema.database, "columns_by_table": by_table}}
        return None

    # ---- chat ----
    def chat(
        self,
        req: ChatRequest,
        *,
        on_progress: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> ChatResponse:
        session_id = validate_session_id(req.session_id)
        key, ev = self._register_request(session_id, req.message, req.request_id, cancel_event)
        try:
            generated = self._generate(
                req.message,
                session_id,
                req.top_k,
                role=req.role,
                on_progress=on_progress,
                cancel_event=ev,
            )
            self._history.add_message(session_id, "user", req.message)
            if generated.status == "needs_clarification":
                content = generated.clarification_question or "Could you clarify your question?"
            elif generated.status == "ok":
                content = generated.reasoning or "Here is the query I generated."
            else:
                content = generated.message or "I could not produce a valid query for that."
            message_id = self._history.add_message(
                session_id,
                "assistant",
                content,
                sql=generated.sql if generated.status == "ok" else None,
                history_id=generated.history_id,
            )
            result = None
            execution_error = None
            # Mutating operations (INSERT/UPDATE/DELETE/CREATE/ALTER/DROP) NEVER auto-execute without explicit user confirmation.
            if req.execute and generated.status == "ok" and generated.sql and not generated.requires_confirmation:
                if on_progress is not None:
                    on_progress("stage", {"stage": "executing", "label": "Executing validated SQL query…"})
                try:
                    t_exec = time.perf_counter()
                    result = self._queries.execute(
                        ExecuteRequest(
                            sql=generated.sql,
                            question=req.message,
                            session_id=session_id,
                            history_id=generated.history_id,
                            page_size=self._settings.default_page_size,
                            role=req.role,
                        )
                    )
                    generated.timings_ms["execution"] = round((time.perf_counter() - t_exec) * 1000, 2)
                except AppError as exc:
                    execution_error = exc.message
            return ChatResponse(
                **generated.model_dump(),
                session_id=session_id,
                message_id=message_id,
                result=result,
                execution_error=execution_error,
            )
        finally:
            self._release_request(key, req.request_id)

    def messages(self, session_id: str) -> ChatHistoryResponse:
        validate_session_id(session_id)
        rows = self._history.get_messages(session_id)
        return ChatHistoryResponse(
            session_id=session_id,
            messages=[
                ChatMessageOut(
                    id=r["id"],
                    role=r["role"],
                    content=r["content"],
                    sql_text=r["sql_text"],
                    history_id=r["history_id"],
                    created_at=r["created_at"],
                )
                for r in rows
            ],
        )

    def reset(self, session_id: str) -> int:
        validate_session_id(session_id)
        return self._history.clear_messages(session_id)
