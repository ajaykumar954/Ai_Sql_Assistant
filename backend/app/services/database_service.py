"""Connection lifecycle, schema cache, role management, and schema indexing."""
from __future__ import annotations

import logging
import threading
from typing import List, Optional, Tuple

from app.config import Settings
from app.core.exceptions import AppError
from app.database.connection import ConnectionManager
from app.database.schema_loader import discover_schema, summarize_tables
from app.rag.pipeline import RAGPipeline
from app.schemas.database import (
    ConnectionRequest,
    ConnectionStatus,
    ConnectionTestResponse,
    IndexingSummary,
    SchemaInfo,
    TableSummary,
    WriteConnectionRequest,
)

logger = logging.getLogger(__name__)


class DatabaseService:
    def __init__(self, settings: Settings, connections: ConnectionManager, pipeline: RAGPipeline):
        self._settings = settings
        self._connections = connections
        self._pipeline = pipeline
        self._schema: Optional[SchemaInfo] = None
        self._schema_cache_key = None
        self._tables_cache: Optional[Tuple[str, List[TableSummary]]] = None
        self._last_indexing: Optional[IndexingSummary] = None
        self._lock = threading.RLock()

    # ---- connection ----
    def test(self, req: ConnectionRequest) -> ConnectionTestResponse:
        version, latency, warnings = self._connections.test(req)
        return ConnectionTestResponse(success=True, message="Connection successful.", server_version=version, latency_ms=latency, warnings=warnings)

    def connect(self, req: ConnectionRequest) -> ConnectionStatus:
        self._connections.connect(req)
        return self.after_connect()

    def connect_write(self, req: WriteConnectionRequest) -> ConnectionStatus:
        primary = self._connections.require()
        self._connections.connect_write(
            ConnectionRequest(
                host=primary.host,
                port=primary.port or 3306,
                username=req.username,
                password=req.password,
                database=primary.database,
            )
        )
        return self.status()

    def disconnect_write(self) -> ConnectionStatus:
        self._connections.disconnect_write()
        return self.status()

    def set_role(self, role: str) -> ConnectionStatus:
        self._connections.set_role(role)
        return self.status()

    def after_connect(self) -> ConnectionStatus:
        """Discover the schema of the (already attached) connection and index it."""
        with self._lock:
            self._schema = None
            self._schema_cache_key = None
            self._tables_cache = None
            self._last_indexing = None
            try:
                schema = self.refresh_schema()
                self._last_indexing = self._pipeline.index_schema(schema)
            except AppError as exc:
                self._last_indexing = IndexingSummary(status="failed", error=exc.message)
                logger.warning("Indexing after connect failed: %s", exc.code)
            except Exception as exc:  # noqa: BLE001 - keep the connection usable even if indexing breaks
                self._last_indexing = IndexingSummary(status="failed", error=f"{type(exc).__name__}")
                logger.exception("Indexing after connect failed")
        return self.status()

    def disconnect(self) -> ConnectionStatus:
        self._connections.disconnect()
        with self._lock:
            self._schema = None
            self._schema_cache_key = None
            self._tables_cache = None
            self._last_indexing = None
        return self.status()

    def status(self) -> ConnectionStatus:
        active = self._connections.active
        if active is None:
            return ConnectionStatus(connected=False, role=self._connections.role)
        try:
            indexed = self._pipeline.store.count()
        except Exception:  # noqa: BLE001 - vector store problems must not break status
            indexed = 0
        schema = self._schema
        write_active = self._connections.write_active
        return ConnectionStatus(
            connected=True,
            host=active.host,
            port=active.port,
            username=active.username,
            database=active.database,
            server_version=active.server_version,
            connected_at=active.connected_at,
            table_count=len(schema.tables) if schema else 0,
            indexed_documents=indexed,
            role=self._connections.role,
            has_write_account=write_active is not None,
            write_username=write_active.username if write_active else None,
            warnings=active.warnings,
            write_warnings=write_active.warnings if write_active else [],
            indexing=self._last_indexing,
        )

    # ---- schema ----
    def refresh_schema(self) -> SchemaInfo:
        active = self._connections.require()
        schema = discover_schema(active.engine, active.database, sample_values=self._settings.index_sample_values)
        with self._lock:
            self._schema = schema
            self._schema_cache_key = (id(active.engine), active.database, self._settings.index_sample_values)
            self._tables_cache = (schema.fingerprint, summarize_tables(schema))
        return schema

    def schema(self) -> SchemaInfo:
        self._connections.require()
        with self._lock:
            active = self._connections.require()
            cache_key = (id(active.engine), active.database, self._settings.index_sample_values)
            if self._schema is None or self._schema_cache_key != cache_key:
                return self.refresh_schema()
            return self._schema

    def tables(self) -> List[TableSummary]:
        s = self.schema()
        with self._lock:
            if self._tables_cache and self._tables_cache[0] == s.fingerprint:
                return self._tables_cache[1]
            summary = summarize_tables(s)
            self._tables_cache = (s.fingerprint, summary)
            return summary

    def reindex(self, force: bool = True) -> IndexingSummary:
        schema = self.refresh_schema()
        summary = self._pipeline.index_schema(schema, force=force)
        self._last_indexing = summary
        return summary
