"""Application settings, loaded from environment variables / .env (never hardcoded)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_ROOT / ".env"), str(PROJECT_ROOT / "backend" / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
        protected_namespaces=("settings_",),
    )

    app_name: str = "AI SQL Database Assistant"
    app_version: str = "1.0.0"
    log_level: str = "INFO"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # Optional auto-connect on startup (use a READ-ONLY account).
    auto_connect: bool = False
    db_host: str = "localhost"
    db_port: int = 3306
    db_user: str = ""
    db_password: str = ""
    db_name: str = "company_db"
    # Optional separate least-privilege write account for confirmed DML/DDL operations.
    write_db_user: str = ""
    write_db_password: str = ""
    db_connect_timeout: int = Field(default=10, ge=1, le=120)
    db_pool_size: int = Field(default=5, ge=1, le=20)
    require_readonly_account: bool = False
    default_user_role: str = "readonly"  # readonly | editor | admin
    allow_drop_operations: bool = True
    confirmation_ttl_seconds: int = Field(default=600, ge=30, le=3600)

    # Query execution limits
    max_rows: int = Field(default=1000, ge=1, le=100000)
    query_timeout_seconds: int = Field(default=30, ge=1, le=600)
    default_page_size: int = Field(default=50, ge=1, le=500)
    request_timeout_seconds: int = Field(default=120, ge=5, le=1800)

    # LLM (Ollama)
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5-coder:7b"
    ollama_timeout_seconds: int = Field(default=180, ge=5, le=1800)
    ollama_num_ctx: int = Field(default=2048, ge=512, le=32768)
    ollama_num_predict: int = Field(default=256, ge=64, le=4096)
    ollama_keep_alive: str = "15m"
    llm_temperature: float = Field(default=0.0, ge=0.0, le=1.0)

    # Embeddings / vector store
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_cache_size: int = Field(default=2048, ge=0, le=50000)
    chroma_dir: Path = PROJECT_ROOT / "storage" / "chroma"
    chroma_collection: str = "sql_assistant"
    documents_dir: Path = PROJECT_ROOT / "documents"
    upload_dir: Path = PROJECT_ROOT / "storage" / "uploads"
    history_db_path: Path = PROJECT_ROOT / "storage" / "history.sqlite3"
    chunk_size: int = Field(default=800, ge=200, le=4000)
    chunk_overlap: int = Field(default=100, ge=0, le=1000)
    ingest_batch_size: int = Field(default=32, ge=1, le=256)

    # Retrieval
    schema_top_k: int = Field(default=4, ge=1, le=20)
    docs_top_k: int = Field(default=3, ge=0, le=20)
    docs_min_relevance: float = Field(default=0.25, ge=0.0, le=1.0)
    schema_min_relevance: float = Field(default=0.18, ge=0.0, le=1.0)
    hybrid_alpha: float = Field(default=0.65, ge=0.0, le=1.0)
    enable_reranking: bool = True
    retrieval_cache_ttl_seconds: int = Field(default=300, ge=0, le=3600)
    max_schema_tables: int = Field(default=8, ge=1, le=40)
    index_sample_values: bool = True
    compact_prompt_schema: bool = True

    # Uploads
    max_upload_mb: int = Field(default=5, ge=1, le=100)

    # Conversation
    history_turns_in_prompt: int = Field(default=3, ge=0, le=10)

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    return Settings()
