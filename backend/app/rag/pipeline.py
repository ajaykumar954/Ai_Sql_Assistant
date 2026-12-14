"""RAG ingestion pipeline: load -> clean -> split -> embed -> store (idempotent, no duplicates)."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from app.config import Settings
from app.rag.document_loader import (
    SCHEMA_TYPES,
    TYPE_UPLOAD,
    load_directory,
    load_file,
    schema_documents,
)
from app.rag.text_splitter import split_documents
from app.rag.vector_store import VectorStore, and_filter, document_id
from app.schemas.database import IndexingSummary, SchemaInfo

logger = logging.getLogger(__name__)


@dataclass
class IngestReport:
    documents: int
    chunks_added: int
    chunks_skipped_duplicate: int


class RAGPipeline:
    def __init__(self, settings: Settings, store: VectorStore):
        self._settings = settings
        self.store = store
        self._version = 0

    @property
    def version(self) -> int:
        return self._version

    def _bump(self) -> None:
        self._version += 1

    # ---- knowledge documents (TXT / PDF) ----
    def ingest_directory(self, directory: Optional[Path] = None) -> IngestReport:
        started = time.perf_counter()
        docs = load_directory(directory or self._settings.documents_dir)
        chunks = split_documents(docs, self._settings)
        added, skipped = self.store.add_documents(chunks)
        if added:
            self._bump()
        logger.info(
            "Ingested %d documents in %.1f ms: %d chunks added, %d duplicates skipped",
            len(docs), (time.perf_counter() - started) * 1000, added, skipped,
        )
        return IngestReport(documents=len(docs), chunks_added=added, chunks_skipped_duplicate=skipped)

    def ingest_file(self, path: Path, document_type: str = TYPE_UPLOAD, display_name: Optional[str] = None) -> IngestReport:
        """Ingest one file. Previous chunks with the same document name are replaced."""
        docs = load_file(path, document_type, display_name)
        name = docs[0].metadata["document_name"]
        new_chunks = split_documents(docs, self._settings)
        new_ids = {document_id(c) for c in new_chunks}
        old = self.store.get(and_filter({"document_name": name}, {"document_type": document_type}), include=[])
        stale = [i for i in old.get("ids", []) if i not in new_ids]
        if stale:
            self.store.delete_ids(stale)
        added, skipped = self.store.add_documents(new_chunks)
        if added or stale:
            self._bump()
        return IngestReport(documents=1, chunks_added=added, chunks_skipped_duplicate=skipped)

    def remove_document(self, document_name: str) -> int:
        removed = self.store.delete_where({"document_name": document_name})
        if removed:
            self._bump()
        return removed

    # ---- schema documents ----
    def index_schema(self, schema: SchemaInfo, force: bool = False) -> IndexingSummary:
        """Incrementally sync the schema documents of one database into ChromaDB.

        New/changed documents are embedded, vanished ones are removed, unchanged ones are untouched.
        `force=True` deletes and rebuilds everything for this database.
        """
        db_filter = and_filter({"database_name": schema.database}, {"document_type": {"$in": SCHEMA_TYPES}})
        docs = schema_documents(schema)
        new_ids = {document_id(d): d for d in docs}
        existing_ids = set(self.store.get(db_filter, include=[]).get("ids", []))
        removed = 0
        if force:
            removed = self.store.delete_ids(existing_ids) if existing_ids else 0
            existing_ids = set()
        else:
            stale = existing_ids - set(new_ids)
            if stale:
                removed = self.store.delete_ids(stale)
        to_add = [d for i, d in new_ids.items() if i not in existing_ids]
        added, _ = self.store.add_documents(to_add) if to_add else (0, 0)
        if added or removed:
            self._bump()
        status = "unchanged" if not added and not removed else "indexed"
        return IndexingSummary(status=status, documents_added=added, documents_removed=removed, documents_total=len(new_ids))

    def remove_schema(self, database: str) -> int:
        removed = self.store.delete_where(and_filter({"database_name": database}, {"document_type": {"$in": SCHEMA_TYPES}}))
        if removed:
            self._bump()
        return removed

    def stats(self) -> dict:
        docs: List[dict] = self.store.list_documents()
        by_type: dict = {}
        for d in docs:
            by_type[d["document_type"]] = by_type.get(d["document_type"], 0) + d["chunks"]
        return {"documents": len(docs), "chunks": sum(d["chunks"] for d in docs), "by_type": by_type}
