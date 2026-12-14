"""Document ingestion, upload handling, re-indexing and retrieval testing."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional

from app.config import Settings
from app.core.exceptions import BadRequestError, PayloadTooLargeError
from app.core.security import ALLOWED_UPLOAD_EXTENSIONS, sanitize_filename
from app.rag.document_loader import TYPE_DOC, TYPE_EXAMPLE, TYPE_UPLOAD
from app.rag.pipeline import RAGPipeline
from app.rag.retriever import Retriever
from app.services.database_service import DatabaseService

logger = logging.getLogger(__name__)


class RAGService:
    def __init__(self, settings: Settings, pipeline: RAGPipeline, retriever: Retriever, db_service: DatabaseService):
        self._settings = settings
        self._pipeline = pipeline
        self._retriever = retriever
        self._db = db_service

    def ingest(self, include_documents: bool = True, include_schema: bool = True) -> Dict[str, Any]:
        result: Dict[str, Any] = {"documents": None, "schema": None}
        if include_documents:
            report = self._pipeline.ingest_directory()
            result["documents"] = report.__dict__
        if include_schema:
            if self._db.status().connected:
                result["schema"] = self._db.reindex(force=False).model_dump()
            else:
                result["schema"] = {"status": "skipped", "error": "No database connected."}
        self._retriever.invalidate_cache()
        return result

    def upload(self, filename: str, data: bytes) -> Dict[str, Any]:
        safe = sanitize_filename(filename, default="document")
        suffix = Path(safe).suffix.lower()
        if suffix not in ALLOWED_UPLOAD_EXTENSIONS:
            raise BadRequestError("Only .txt and .pdf files can be uploaded.")
        if not data:
            raise BadRequestError("The uploaded file is empty.")
        if len(data) > self._settings.max_upload_bytes:
            raise PayloadTooLargeError(f"File exceeds the {self._settings.max_upload_mb} MB limit.")
        if suffix == ".pdf" and not data.startswith(b"%PDF-"):
            raise BadRequestError("The file is not a valid PDF.")
        if suffix == ".txt" and b"\x00" in data[:4096]:
            raise BadRequestError("The file does not look like plain text.")
        self._settings.upload_dir.mkdir(parents=True, exist_ok=True)
        target = (self._settings.upload_dir / safe).resolve()
        if self._settings.upload_dir.resolve() not in target.parents:
            raise BadRequestError("Invalid file name.")
        target.write_bytes(data)
        try:
            report = self._pipeline.ingest_file(target, TYPE_UPLOAD, display_name=safe)
        except Exception:
            target.unlink(missing_ok=True)
            raise
        self._retriever.invalidate_cache()
        return {"document_name": safe, "status": "ingested", **report.__dict__}

    def documents(self) -> Dict[str, Any]:
        docs = self._pipeline.store.list_documents()
        return {"documents": docs, "stats": self._pipeline.stats()}

    def delete_document(self, name: str) -> int:
        removed = self._pipeline.remove_document(name)
        (self._settings.upload_dir / sanitize_filename(name)).unlink(missing_ok=True)
        self._retriever.invalidate_cache()
        return removed

    def reindex(self, include_documents: bool = False) -> Dict[str, Any]:
        result: Dict[str, Any] = {"schema": None, "documents": None}
        if self._db.status().connected:
            result["schema"] = self._db.reindex(force=True).model_dump()
        else:
            result["schema"] = {"status": "skipped", "error": "No database connected."}
        if include_documents:
            self._pipeline.store.delete_where({"document_type": {"$in": [TYPE_DOC, TYPE_EXAMPLE]}})
            report = self._pipeline.ingest_directory()
            uploads = 0
            for path in sorted(self._settings.upload_dir.glob("*")):
                if path.suffix.lower() in ALLOWED_UPLOAD_EXTENSIONS and path.is_file():
                    self._pipeline.ingest_file(path, TYPE_UPLOAD, display_name=path.name)
                    uploads += 1
            result["documents"] = {**report.__dict__, "uploads_reingested": uploads}
        self._retriever.invalidate_cache()
        return result

    def search(self, query: str, top_k: int, document_type: Optional[str] = None) -> Dict[str, Any]:
        status = self._db.status()
        database = status.database if status.connected else None
        results = self._retriever.search(query, top_k, document_type, database)
        return {"query": query, "top_k": top_k, "results": results}
