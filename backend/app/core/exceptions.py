"""Application exceptions and FastAPI handlers. Error bodies never contain secrets."""
from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class AppError(Exception):
    status_code = 500
    code = "internal_error"

    def __init__(self, message: str, details: Optional[Any] = None):
        super().__init__(message)
        self.message = message
        self.details = details


class DatabaseNotConnectedError(AppError):
    status_code = 409
    code = "database_not_connected"


class DatabaseConnectionError(AppError):
    status_code = 400
    code = "database_connection_failed"


class SchemaDiscoveryError(AppError):
    status_code = 500
    code = "schema_discovery_failed"


class SQLValidationError(AppError):
    status_code = 422
    code = "sql_validation_failed"


class PermissionDeniedError(AppError):
    status_code = 403
    code = "permission_denied"


class ConfirmationRequiredError(AppError):
    status_code = 409
    code = "confirmation_required"


class QueryExecutionError(AppError):
    status_code = 400
    code = "query_execution_failed"


class QueryTimeoutError(AppError):
    status_code = 408
    code = "query_timeout"


class LLMUnavailableError(AppError):
    status_code = 503
    code = "llm_unavailable"


class LLMOutputError(AppError):
    status_code = 502
    code = "llm_bad_output"


class RAGError(AppError):
    status_code = 500
    code = "rag_error"


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"


class BadRequestError(AppError):
    status_code = 400
    code = "bad_request"


class PayloadTooLargeError(AppError):
    status_code = 413
    code = "payload_too_large"


def _body(code: str, message: str, details: Any = None) -> dict:
    err = {"code": code, "message": message}
    if details is not None:
        err["details"] = details
    return {"error": err}


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError):
        if exc.status_code >= 500:
            logger.error("%s: %s", exc.code, exc.message)
        return JSONResponse(status_code=exc.status_code, content=_body(exc.code, exc.message, exc.details))

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        details = [
            {"field": ".".join(str(p) for p in e.get("loc", []) if p != "body"), "message": e.get("msg", "invalid")}
            for e in exc.errors()
        ]
        return JSONResponse(status_code=422, content=_body("invalid_request", "Request validation failed.", details))

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        return JSONResponse(status_code=exc.status_code, content=_body("http_error", str(exc.detail)))

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):
        logger.exception("Unhandled error: %s", type(exc).__name__)
        return JSONResponse(status_code=500, content=_body("internal_error", "An unexpected server error occurred."))
