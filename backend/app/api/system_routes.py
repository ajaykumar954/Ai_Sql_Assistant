from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.dependencies import Container, get_container
from app.rag.embeddings import is_loaded

router = APIRouter(prefix="/api", tags=["system"])


class LLMSelect(BaseModel):
    model: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._:/-]+$")


@router.get("/health")
def health(c: Container = Depends(get_container)) -> Dict[str, Any]:
    """Liveness + dependency summary. Always 200 so container health checks only reflect the API itself."""
    ollama = c.llm.status()
    try:
        chunks = c.vector_store.count()
        vector_ok = True
    except Exception:  # noqa: BLE001
        chunks, vector_ok = 0, False
    ready = bool(ollama["available"]) and vector_ok
    return {
        "status": "ok" if ready else "degraded",
        "app": c.settings.app_name,
        "version": c.settings.app_version,
        "database": {"connected": c.connections.is_connected},
        "ollama": ollama,
        "vector_store": {"ok": vector_ok, "chunks": chunks, "embedding_model_loaded": is_loaded()},
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


@router.get("/models")
def models(c: Container = Depends(get_container)) -> Dict[str, Any]:
    status = c.llm.status()
    return {
        "llm": {
            "provider": "ollama",
            "base_url": c.settings.ollama_base_url,
            "configured_model": c.llm.model,
            "default_model": c.settings.ollama_model,
            "available": status["available"],
            "model_installed": status["model_installed"],
            "installed_models": status["installed"],
            "message": status["message"],
            "suggested_low_memory_model": "qwen2.5-coder:3b",
        },
        "embedding": {
            "provider": "sentence-transformers (HuggingFace)",
            "model": c.settings.embedding_model,
            "device": "cpu",
            "loaded": is_loaded(),
            "cache": c.vector_store.embedding_cache_stats(),
        },
        "retrieval": {
            "schema_top_k": c.settings.schema_top_k,
            "docs_top_k": c.settings.docs_top_k,
            "chunk_size": c.settings.chunk_size,
            "chunk_overlap": c.settings.chunk_overlap,
            "hybrid_alpha": c.settings.hybrid_alpha,
            "reranking": c.settings.enable_reranking,
        },
        "limits": {
            "max_rows": c.settings.max_rows,
            "query_timeout_seconds": c.settings.query_timeout_seconds,
            "ollama_timeout_seconds": c.settings.ollama_timeout_seconds,
            "request_timeout_seconds": c.settings.request_timeout_seconds,
        },
        "security": {
            "role": c.connections.role,
            "has_write_account": c.connections.has_write_account,
            "allow_drop_operations": c.settings.allow_drop_operations,
        },
    }


@router.put("/models/llm")
def select_llm(req: LLMSelect, c: Container = Depends(get_container)) -> Dict[str, Any]:
    """Switch the Ollama model for this server process (reset on restart; set OLLAMA_MODEL to persist)."""
    c.llm.set_model(req.model)
    return {"configured_model": c.llm.model, "persisted": False}


@router.get("/stats")
def stats(c: Container = Depends(get_container)) -> Dict[str, Any]:
    status = c.db_service.status()
    return {
        **c.history.stats(),
        "connected": status.connected,
        "database": status.database,
        "table_count": status.table_count,
        "indexed_documents": status.indexed_documents,
    }
