"""Single shared HuggingFace embedding model (loaded lazily, once per process) with LRU embedding cache."""
from __future__ import annotations

import hashlib
import logging
import threading
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from langchain_core.embeddings import Embeddings

from app.config import Settings

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_instance: Optional[Embeddings] = None


def _text_key(namespace: str, text: str) -> str:
    return hashlib.sha256(f"{namespace}\x00{text}".encode("utf-8")).hexdigest()[:32]


class CachedEmbeddings(Embeddings):
    """Thread-safe LRU cache around an Embeddings backend to prevent redundant re-embedding."""

    def __init__(self, inner: Embeddings, maxsize: int = 2048, namespace: str = "default"):
        self._inner = inner
        self._maxsize = max(0, int(maxsize))
        self._namespace = namespace
        self._cache: OrderedDict[str, List[float]] = OrderedDict()
        self._lock = threading.Lock()
        self._hits = 0
        self._misses = 0

    @property
    def inner(self) -> Embeddings:
        return self._inner

    def _get(self, key: str) -> Optional[List[float]]:
        if self._maxsize <= 0:
            return None
        with self._lock:
            vec = self._cache.get(key)
            if vec is not None:
                self._cache.move_to_end(key)
                self._hits += 1
                return vec
            self._misses += 1
            return None

    def _put(self, key: str, vec: List[float]) -> None:
        if self._maxsize <= 0:
            return
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
            self._cache[key] = vec
            while len(self._cache) > self._maxsize:
                self._cache.popitem(last=False)

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        if self._maxsize <= 0:
            return self._inner.embed_documents(texts)
        keys = [_text_key(self._namespace, t) for t in texts]
        out: List[Optional[List[float]]] = [None] * len(texts)
        missing_indices: List[int] = []
        missing_texts: List[str] = []
        seen_missing: Dict[str, int] = {}

        for idx, (text, key) in enumerate(zip(texts, keys)):
            cached = self._get(key)
            if cached is not None:
                out[idx] = cached
            elif key in seen_missing:
                # Duplicate text in the same batch: embed once
                continue
            else:
                seen_missing[key] = len(missing_texts)
                missing_indices.append(idx)
                missing_texts.append(text)

        if missing_texts:
            computed = self._inner.embed_documents(missing_texts)
            for key, vec in zip([keys[i] for i in missing_indices], computed):
                self._put(key, vec)
            for idx, key in enumerate(keys):
                if out[idx] is None:
                    out[idx] = self._cache.get(key) or computed[seen_missing[key]]

        return [v for v in out if v is not None]

    def embed_query(self, text: str) -> List[float]:
        key = _text_key(self._namespace, text)
        cached = self._get(key)
        if cached is not None:
            return cached
        vec = self._inner.embed_query(text)
        self._put(key, vec)
        return vec

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
            self._hits = 0
            self._misses = 0

    def cache_stats(self) -> Dict[str, Any]:
        with self._lock:
            total = self._hits + self._misses
            return {
                "hits": self._hits,
                "misses": self._misses,
                "size": len(self._cache),
                "maxsize": self._maxsize,
                "hit_rate": round(self._hits / total, 4) if total else 0.0,
            }


def wrap_cached_embeddings(embeddings: Embeddings, settings: Settings) -> CachedEmbeddings:
    if isinstance(embeddings, CachedEmbeddings):
        return embeddings
    ns = f"{type(embeddings).__name__}:{settings.embedding_model}"
    return CachedEmbeddings(embeddings, maxsize=settings.embedding_cache_size, namespace=ns)


def get_embeddings(settings: Settings) -> Embeddings:
    global _instance
    with _lock:
        if _instance is None:
            from langchain_huggingface import HuggingFaceEmbeddings  # imported lazily: heavy import

            logger.info("Loading embedding model %s (first use may download it)", settings.embedding_model)
            raw = HuggingFaceEmbeddings(
                model_name=settings.embedding_model,
                model_kwargs={"device": "cpu"},
                encode_kwargs={"normalize_embeddings": True, "batch_size": settings.ingest_batch_size},
            )
            _instance = wrap_cached_embeddings(raw, settings)
        return _instance


def preload_embeddings(settings: Settings) -> Embeddings:
    return get_embeddings(settings)


def set_embeddings(embeddings: Optional[Embeddings]) -> None:
    """Override the shared model (used by tests to avoid downloading weights)."""
    global _instance
    with _lock:
        _instance = embeddings


def is_loaded() -> bool:
    return _instance is not None


class LazyEmbeddings(Embeddings):
    """Defers loading the real model until text actually has to be embedded."""

    def __init__(self, settings: Settings):
        self._settings = settings

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return get_embeddings(self._settings).embed_documents(texts)

    def embed_query(self, text: str) -> List[float]:
        return get_embeddings(self._settings).embed_query(text)

    def cache_stats(self) -> Optional[Dict[str, Any]]:
        if isinstance(_instance, CachedEmbeddings):
            return _instance.cache_stats()
        return None
