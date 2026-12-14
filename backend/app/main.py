"""FastAPI application entry point."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import SecretStr

from app.api import chat_routes, database_routes, history_routes, rag_routes, sql_routes, system_routes
from app.config import get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import setup_logging
from app.dependencies import get_container
from app.schemas.database import ConnectionRequest

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging(settings.log_level)
    container = get_container()
    if settings.auto_connect and settings.db_user:
        try:
            container.connections.connect(
                ConnectionRequest(
                    host=settings.db_host, port=settings.db_port, username=settings.db_user,
                    password=SecretStr(settings.db_password), database=settings.db_name,
                )
            )
            container.db_service.after_connect()
            logger.info("Auto-connected to '%s'", settings.db_name)
        except Exception as exc:  # noqa: BLE001 - the API must still start
            logger.warning("Auto-connect failed: %s", getattr(exc, "message", type(exc).__name__))
    yield
    container.connections.disconnect()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="Natural-language to SQL assistant using RAG (ChromaDB), Ollama and SQLGlot validation.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
        expose_headers=["Content-Disposition"],
    )
    register_exception_handlers(app)
    for module in (system_routes, database_routes, rag_routes, sql_routes, chat_routes, history_routes):
        app.include_router(module.router)
    return app


app = create_app()
