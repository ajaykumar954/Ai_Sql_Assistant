"""ChromaDB persistence through langchain-chroma, with deterministic IDs, cached embeddings, and vector search."""
from __future__ import annotations

import hashlib
import logging
import threading
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Tuple

from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings

from app.config import Settings
from app.core.exceptions import RAGError
from app.rag.embeddings import CachedEmbeddings, LazyEmbeddings, wrap_cached_embeddings

logger = logging.getLogger(__name__)


def and_filter(*conditions: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    conds = [c for c in conditions if c]
    if not conds:
        return None
    return conds[0] if len(conds) == 1 else {"$and": conds}


def document_id(doc: Document) -> str:
    m = doc.metadata
    key = "|".join(
        str(x)
        for x in (m.get("document_type"), m.get("database_name"), m.get("document_name"), m.get("chunk_index", 0), doc.page_content)
    )
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:40]


class VectorStore:
    def __init__(self, settings: Settings, embeddings: Optional[Embeddings] = None):
        self._settings = settings
        self._embeddings: Optional[Embeddings] = wrap_cached_embeddings(embeddings, settings) if embeddings is not None else None
        self._lazy: Optional[LazyEmbeddings] = None if embeddings is not None else LazyEmbeddings(settings)
        self._store: Optional[Chroma] = None
        self._lock = threading.RLock()
        self._version = 0

    @property
    def version(self) -> int:
        return self._version

    @property
    def embedding_fn(self) -> Embeddings:
        return self._embeddings if self._embeddings is not None else self._lazy  # type: ignore[return-value]

    @property
    def store(self) -> Chroma:
        with self._lock:
            if self._store is None:
                try:
                    self._settings.chroma_dir.mkdir(parents=True, exist_ok=True)
                    self._store = Chroma(
                        collection_name=self._settings.chroma_collection,
                        embedding_function=self.embedding_fn,
                        persist_directory=str(self._settings.chroma_dir),
                        collection_metadata={"hnsw:space": "cosine"},
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.error("Vector store initialisation failed: %s", type(exc).__name__)
                    raise RAGError(
                        f"Could not initialise the vector store or embedding model ({type(exc).__name__}). "
                        "The embedding model is downloaded on first use; check internet access and disk space."
                    ) from None
            return self._store

    def embed_query(self, query: str) -> List[float]:
        return self.embedding_fn.embed_query(query)

    def embedding_cache_stats(self) -> Optional[Dict[str, Any]]:
        fn = self.embedding_fn
        if isinstance(fn, CachedEmbeddings):
            return fn.cache_stats()
        if isinstance(fn, LazyEmbeddings):
            return fn.cache_stats()
        return None

    # ---- writes ----
    def add_documents(self, docs: List[Document]) -> Tuple[int, int]:
        """Add documents that are not stored yet (skipping existing IDs before embedding). Returns (added, skipped)."""
        if not docs:
            return 0, 0
        added = skipped = 0
        batch_size = self._settings.ingest_batch_size
        for start in range(0, len(docs), batch_size):
            batch = docs[start : start + batch_size]
            ids = [document_id(d) for d in batch]
            # Fetch IDs only (no documents/metadatas/embeddings) for fast existence check.
            existing = set(self.store.get(ids=ids, include=[]).get("ids", []))
            fresh: Dict[str, Document] = {}
            for i, d in zip(ids, batch):
                if i not in existing and i not in fresh:
                    fresh[i] = d
            skipped += len(batch) - len(fresh)
            if fresh:
                self.store.add_documents(list(fresh.values()), ids=list(fresh.keys()))
                added += len(fresh)
                self._version += 1
        return added, skipped

    def delete_ids(self, ids: Iterable[str]) -> int:
        ids = list(ids)
        for start in range(0, len(ids), 500):
            self.store.delete(ids=ids[start : start + 500])
        if ids:
            self._version += 1
        return len(ids)

    def delete_where(self, where: Dict[str, Any]) -> int:
        found = self.store.get(where=where, include=[]).get("ids", [])
        return self.delete_ids(found)

    # ---- reads ----
    def get(self, where: Optional[Dict[str, Any]] = None, include: Optional[List[str]] = None) -> Dict[str, Any]:
        return self.store.get(where=where, include=include or ["metadatas", "documents"])

    def search_by_vector(
        self, vector: List[float], k: int, where: Optional[Dict[str, Any]] = None
    ) -> List[Tuple[Document, float]]:
        """Direct Chroma vector query using a precomputed embedding (avoids double embedding)."""
        if k <= 0:
            return []
        total = self.count()
        if total == 0:
            return []
        n_results = min(k, total)
        kwargs: Dict[str, Any] = {
            "query_embeddings": [vector],
            "n_results": n_results,
            "include": ["documents", "metadatas", "distances"],
        }
        if where is not None:
            kwargs["where"] = where
        try:
            res = self.store._collection.query(**kwargs)
        except Exception:
            # Fallback if filter scope has fewer docs than n_results in some Chroma backends
            scoped_ids = self.store.get(where=where, include=[]).get("ids", [])
            if not scoped_ids:
                return []
            kwargs["n_results"] = min(n_results, len(scoped_ids))
            res = self.store._collection.query(**kwargs)

        docs = (res.get("documents") or [[]])[0]
        metas = (res.get("metadatas") or [[]])[0]
        dists = (res.get("distances") or [[]])[0]
        out: List[Tuple[Document, float]] = []
        for text, meta, dist in zip(docs, metas, dists):
            out.append((Document(page_content=text or "", metadata=meta or {}), round(1.0 - float(dist), 4)))
        return out

    def search(self, query: str, k: int, where: Optional[Dict[str, Any]] = None) -> List[Tuple[Document, float]]:
        """Similarity search. Relevance = 1 - cosine distance (higher is better)."""
        if k <= 0:
            return []
        vec = self.embed_query(query)
        return self.search_by_vector(vec, k, where=where)

    def count(self) -> int:
        return int(self.store._collection.count())

    def list_documents(self) -> List[Dict[str, Any]]:
        data = self.get(include=["metadatas"])
        groups: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
        counts: Dict[Tuple[str, str, str], int] = defaultdict(int)
        for meta in data.get("metadatas", []) or []:
            key = (str(meta.get("document_name")), str(meta.get("document_type")), str(meta.get("database_name")))
            counts[key] += 1
            groups.setdefault(
                key,
                {
                    "document_name": key[0],
                    "document_type": key[1],
                    "database_name": key[2],
                    "source": meta.get("source", ""),
                },
            )
        out = []
        for key, info in groups.items():
            info["chunks"] = counts[key]
            out.append(info)
        return sorted(out, key=lambda d: (d["document_type"], d["document_name"]))

    def close(self) -> None:
        with self._lock:
            self._store = None
