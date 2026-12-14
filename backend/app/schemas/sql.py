"""Pydantic models for SQL generation, validation, execution, explanation, optimisation, history, RAG, export."""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, Field


class ValidationOut(BaseModel):
    is_valid: bool
    errors: List[str] = []
    warnings: List[str] = []
    schema_issues: List[str] = []
    normalized_sql: Optional[str] = None
    statement_type: Optional[str] = None
    operation_category: str = "read"
    requires_confirmation: bool = False
    risk_level: str = "low"
    tables: List[str] = []


class ValidateRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=20000)
    role: Optional[str] = None


class SourceInfo(BaseModel):
    type: Optional[str] = None
    name: Optional[str] = None
    table_name: Optional[str] = ""
    relevance: Optional[float] = None
    via: Optional[str] = None
    preview: Optional[str] = None


class ExplanationOut(BaseModel):
    summary: Optional[str] = None
    steps: List[str] = []


GenerationStatus = Literal["ok", "needs_clarification", "invalid_sql", "error"]


class GenerateRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    session_id: Optional[str] = None
    top_k: Optional[int] = Field(default=None, ge=1, le=20)
    role: Optional[str] = None


class GenerateResponse(BaseModel):
    status: GenerationStatus
    question: str
    sql: Optional[str] = None
    needs_clarification: bool = False
    clarification_question: Optional[str] = None
    reasoning: Optional[str] = None
    validation: Optional[ValidationOut] = None
    explanation: Optional[ExplanationOut] = None
    sources: List[SourceInfo] = []
    tables: List[str] = []
    model: Optional[str] = None
    attempts: int = 0
    duration_ms: float = 0
    timings_ms: Dict[str, float] = {}
    metadata: Optional[Dict[str, Any]] = None
    history_id: Optional[int] = None
    requires_confirmation: bool = False
    confirmation_token: Optional[str] = None
    operation_category: str = "read"
    statement_type: Optional[str] = None
    risk_level: str = "low"
    message: Optional[str] = None


ScalarParam = Union[str, int, float, bool, None]


class ExecuteRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=20000)
    question: Optional[str] = Field(default=None, max_length=2000)
    session_id: Optional[str] = None
    history_id: Optional[int] = None
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=500)
    params: Optional[Dict[str, ScalarParam]] = None
    confirmed: bool = False
    confirmation_token: Optional[str] = None
    role: Optional[str] = None


class ExecuteResponse(BaseModel):
    columns: List[str]
    rows: List[List[Any]]
    row_count: int  # rows on this page
    total_rows: int  # rows fetched (capped by MAX_ROWS)
    page: int
    page_size: int
    total_pages: int
    truncated: bool
    duration_ms: float
    executed_sql: str
    statement_type: Optional[str] = None
    operation_category: str = "read"
    affected_rows: Optional[int] = None
    lastrowid: Optional[int] = None
    message: Optional[str] = None
    schema_refreshed: bool = False
    warnings: List[str] = []
    history_id: Optional[int] = None


class ExplainRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=20000)
    use_llm: bool = False


class OptimizeRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=20000)
    compare_sql: Optional[str] = Field(default=None, max_length=20000)
    use_llm: bool = False


class OptimizationIssue(BaseModel):
    severity: Literal["info", "warning", "high"]
    code: str
    message: str
    suggestion: Optional[str] = None


class OptimizeResponse(BaseModel):
    issues: List[OptimizationIssue] = []
    index_suggestions: List[str] = []
    plan: List[Dict[str, Any]] = []
    plan_findings: List[str] = []
    plan_error: Optional[str] = None
    comparison: Optional[Dict[str, Any]] = None
    llm_notes: Optional[str] = None
    note: str = "Suggestions only. Nothing was changed in your database."


class HistoryItem(BaseModel):
    id: int
    session_id: Optional[str] = None
    database_name: Optional[str] = None
    question: Optional[str] = None
    sql_text: str
    status: str
    statement_type: Optional[str] = None
    operation_category: Optional[str] = "read"
    confirmed: bool = False
    user_role: Optional[str] = None
    db_user: Optional[str] = None
    affected_rows: Optional[int] = None
    error: Optional[str] = None
    duration_ms: Optional[float] = None
    row_count: Optional[int] = None
    created_at: str


class HistoryList(BaseModel):
    items: List[HistoryItem]
    total: int


class RagIngestRequest(BaseModel):
    include_documents: bool = True
    include_schema: bool = True


class RagReindexRequest(BaseModel):
    include_documents: bool = False


class RagSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    top_k: int = Field(default=4, ge=1, le=20)
    document_type: Optional[str] = None


class CsvExportRequest(BaseModel):
    columns: List[str] = Field(min_length=1, max_length=500)
    rows: List[List[Any]] = Field(max_length=100000)
    filename: Optional[str] = Field(default=None, max_length=100)
