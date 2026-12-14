from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from pathlib import Path
from typing import Callable, List, Optional

import pytest
from langchain_core.embeddings import Embeddings

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.config import Settings  # noqa: E402
from app.dependencies import Container, get_container  # noqa: E402
from app.rag.embeddings import set_embeddings  # noqa: E402
from tests.sqlite_fixture import ROOT, build_sqlite_engine  # noqa: E402


class FakeEmbeddings(Embeddings):
    """Deterministic bag-of-words hashing embeddings: no model download, similar words => similar vectors."""

    DIM = 384

    @staticmethod
    def _stem(tok: str) -> str:
        if tok.endswith("ies") and len(tok) > 4:
            return tok[:-3] + "y"
        if tok.endswith("s") and not tok.endswith("ss") and len(tok) > 3:
            return tok[:-1]
        return tok

    def _vec(self, text: str) -> List[float]:
        v = [0.0] * self.DIM
        for tok in re.findall(r"[a-z0-9]+", text.lower()):
            for part in tok.split("_"):
                idx = int(hashlib.md5(self._stem(part).encode()).hexdigest(), 16) % self.DIM
                v[idx] += 1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed_documents(self, texts: List[str]) -> List[List[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> List[float]:
        return self._vec(text)


class FakeLLM:
    """Scripted stand-in for OllamaClient (tests the pipeline, NOT the quality of a real model)."""

    def __init__(self, responder: Optional[Callable[[str], str]] = None):
        self.model = "fake-model"
        self.responder = responder
        self.queue: List[str] = []
        self.prompts: List[str] = []

    def set_model(self, model: str) -> None:
        self.model = model

    def push(self, **payload) -> None:
        self.queue.append(json.dumps(payload))

    def generate(self, system: str, user: str, json_mode: bool = False) -> str:
        self.prompts.append(user)
        if self.queue:
            return self.queue.pop(0)
        if self.responder:
            return self.responder(user)
        return json.dumps({"needs_clarification": True, "clarification_question": "What do you mean?", "sql": ""})

    def status(self) -> dict:
        return {"available": True, "model": self.model, "model_installed": True, "installed": [self.model], "message": "ok"}

    def list_models(self, timeout: float = 3.0) -> List[str]:
        return [self.model]


@pytest.fixture()
def settings(tmp_path) -> Settings:
    return Settings(
        chroma_dir=tmp_path / "chroma",
        upload_dir=tmp_path / "uploads",
        history_db_path=tmp_path / "history.sqlite3",
        documents_dir=ROOT / "documents",
        docs_min_relevance=0.05,
        max_rows=100,
        query_timeout_seconds=5,
        index_sample_values=True,
    )


@pytest.fixture()
def fake_llm() -> FakeLLM:
    return FakeLLM()


@pytest.fixture()
def container(settings, fake_llm) -> Container:
    embeddings = FakeEmbeddings()
    set_embeddings(embeddings)
    c = Container(settings, llm=fake_llm, embeddings=embeddings)
    yield c
    c.connections.disconnect()
    c.history.close()
    set_embeddings(None)


@pytest.fixture()
def connected(container) -> Container:
    """Container attached to the SQLite twin of company_db and with its schema indexed."""
    container.connections.attach_engine(build_sqlite_engine(), "company_db")
    container.db_service.after_connect()
    container.pipeline.ingest_directory()
    return container


@pytest.fixture()
def client(connected):
    from fastapi.testclient import TestClient

    from app.main import app

    app.dependency_overrides[get_container] = lambda: connected
    yield TestClient(app)  # no `with`: the startup hook (auto-connect) must not run in tests
    app.dependency_overrides.clear()


@pytest.fixture()
def disconnected_client(container):
    from fastapi.testclient import TestClient

    from app.main import app

    app.dependency_overrides[get_container] = lambda: container
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture()
def schema(connected):
    return connected.db_service.schema()
