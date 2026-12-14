"""Dependency container (one instance per process). Tests can override `get_container`."""
from __future__ import annotations

from functools import lru_cache
from typing import Optional

from langchain_core.embeddings import Embeddings

from app.config import Settings, get_settings
from app.database.connection import ConnectionManager
from app.database.history_db import HistoryDB
from app.llm.ollama_client import OllamaClient
from app.llm.sql_explainer import SQLExplainer
from app.llm.sql_generator import SQLGenerator
from app.llm.sql_optimizer import SQLOptimizer
from app.rag.pipeline import RAGPipeline
from app.rag.retriever import Retriever
from app.rag.vector_store import VectorStore
from app.services.chat_service import ChatService
from app.services.database_service import DatabaseService
from app.services.query_service import QueryService
from app.services.rag_service import RAGService


class Container:
    def __init__(self, settings: Optional[Settings] = None, llm: Optional[OllamaClient] = None, embeddings: Optional[Embeddings] = None):
        self.settings = settings or get_settings()
        s = self.settings
        self.connections = ConnectionManager(s)
        self.history = HistoryDB(s.history_db_path)
        self.vector_store = VectorStore(s, embeddings)
        self.pipeline = RAGPipeline(s, self.vector_store)
        self.retriever = Retriever(s, self.vector_store)
        self.llm = llm or OllamaClient(s)
        self.generator = SQLGenerator(s, self.llm, self.retriever)
        self.explainer = SQLExplainer(self.llm)
        self.optimizer = SQLOptimizer(self.llm)
        self.db_service = DatabaseService(s, self.connections, self.pipeline)
        self.rag_service = RAGService(s, self.pipeline, self.retriever, self.db_service)
        self.query_service = QueryService(s, self.connections, self.db_service, self.history, self.explainer, self.optimizer)
        self.chat_service = ChatService(
            s, self.db_service, self.generator, self.explainer, self.query_service, self.history, lambda: self.llm.model
        )


@lru_cache
def get_container() -> Container:
    return Container()
