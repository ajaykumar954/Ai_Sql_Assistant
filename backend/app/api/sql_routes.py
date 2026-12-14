from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from app.dependencies import Container, get_container
from app.schemas.sql import (
    CsvExportRequest,
    ExecuteRequest,
    ExecuteResponse,
    ExplainRequest,
    ExplanationOut,
    GenerateRequest,
    GenerateResponse,
    OptimizeRequest,
    OptimizeResponse,
    ValidateRequest,
    ValidationOut,
)
from app.utils.csv_export import build_csv, safe_download_name

router = APIRouter(tags=["sql"])


@router.post("/api/sql/generate", response_model=GenerateResponse)
def generate(req: GenerateRequest, c: Container = Depends(get_container)):
    return c.chat_service.generate(req)


@router.post("/api/sql/validate", response_model=ValidationOut)
def validate(req: ValidateRequest, c: Container = Depends(get_container)):
    return c.query_service.validate(req.sql, role=req.role)


@router.post("/api/sql/execute", response_model=ExecuteResponse)
def execute(req: ExecuteRequest, c: Container = Depends(get_container)):
    return c.query_service.execute(req)


@router.post("/api/sql/explain", response_model=ExplanationOut)
def explain(req: ExplainRequest, c: Container = Depends(get_container)):
    return c.query_service.explain(req)


@router.post("/api/sql/optimize", response_model=OptimizeResponse)
def optimize(req: OptimizeRequest, c: Container = Depends(get_container)):
    return c.query_service.optimize(req)


@router.post("/api/export/csv")
def export_csv(req: CsvExportRequest):
    data = build_csv(req.columns, req.rows)
    filename = safe_download_name(req.filename, "csv")
    return Response(
        content=data,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "X-Content-Type-Options": "nosniff"},
    )
