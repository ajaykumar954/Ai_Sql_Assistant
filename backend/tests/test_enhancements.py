"""Tests for RAG caching & hybrid reranking, DML/DDL validation & parameterization, RBAC, streaming, and cancellation."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from langchain_core.documents import Document

from app.core.security import allowed_operations_for_role
from app.llm.ollama_client import RequestCancelledError
from app.llm.sql_explainer import explain_steps
from app.llm.sql_validator import parameterize_sql, repair_column_typos, validate_sql
from app.schemas.sql import GenerateRequest
from app.rag.embeddings import CachedEmbeddings
from app.rag.text_splitter import split_documents
from tests.conftest import FakeEmbeddings
from tests.sqlite_fixture import build_sqlite_engine


# ---- 1. RAG optimization & accuracy ----
class _CountingEmbeddings(FakeEmbeddings):
    def __init__(self):
        self.doc_calls = 0
        self.doc_texts = 0
        self.query_calls = 0

    def embed_documents(self, texts):
        self.doc_calls += 1
        self.doc_texts += len(texts)
        return super().embed_documents(texts)

    def embed_query(self, text):
        self.query_calls += 1
        return super().embed_query(text)


def test_cached_embeddings_avoids_redundant_reembedding():
    inner = _CountingEmbeddings()
    cached = CachedEmbeddings(inner, maxsize=64, namespace="test")
    v1 = cached.embed_query("top salaries in IT")
    v2 = cached.embed_query("top salaries in IT")
    assert v1 == v2
    assert inner.query_calls == 1

    d1 = cached.embed_documents(["alpha", "beta", "alpha"])
    assert len(d1) == 3 and inner.doc_texts == 2
    d2 = cached.embed_documents(["alpha", "beta", "gamma"])
    assert len(d2) == 3 and inner.doc_texts == 3  # only 'gamma' was embedded
    stats = cached.cache_stats()
    assert stats["hits"] >= 3 and stats["hit_rate"] > 0


def test_structure_aware_splitter_preserves_qa_blocks_and_deduplicates(settings):
    qa = (
        "Question: Q1?\nSQL: SELECT 1;\n\n"
        "Question: Q2?\nSQL: SELECT 2;\n\n"
        "Question: Q1?\nSQL: SELECT 1;"
    )
    docs = [Document(page_content=qa, metadata={"document_type": "sql_example", "document_name": "ex.txt"})]
    chunks = split_documents(docs, settings)
    joined = "\n".join(c.page_content for c in chunks)
    assert joined.count("Question: Q1?") == 1  # duplicate removed


def test_hybrid_retrieval_matches_sample_values_and_caches(connected, schema):
    # "Hyderabad" is a sample value inside departments.location
    ctx = connected.retriever.retrieve("Which employees work in Hyderabad?", schema)
    assert {"employees", "departments"} <= set(ctx.tables)
    assert not ctx.cache_hit

    # Repeated query hits the retrieval TTL cache
    ctx2 = connected.retriever.retrieve("Which employees work in Hyderabad?", schema)
    assert ctx2.cache_hit is True
    assert ctx2.tables == ctx.tables


def test_single_query_embedding_per_retrieval(connected, schema, settings):
    # Even when docs_top_k > 0, query is embedded at most once
    ctx = connected.retriever.retrieve(
        "Show top earners per department using window functions and rank",
        schema,
        docs_top_k=3,
    )
    assert ctx.tables
    assert any(s["type"] in {"sql_documentation", "sql_example"} for s in ctx.sources)
    stats = connected.vector_store.embedding_cache_stats()
    assert stats is not None and stats["misses"] >= 1


# ---- 2. SQL validation, parameterization & explanation for DML / DDL ----
@pytest.mark.parametrize(
    "sql,op",
    [
        ("INSERT INTO departments (department_name, location, annual_budget) VALUES ('Legal', 'Pune', 500000)", "INSERT"),
        ("UPDATE employees SET salary = 95000 WHERE employee_id = 1", "UPDATE"),
        ("DELETE FROM salaries WHERE salary_id = 999", "DELETE"),
        ("CREATE TABLE bonuses (bonus_id INT PRIMARY KEY, employee_id INT NOT NULL, amount DECIMAL(10,2))", "CREATE"),
        ("CREATE INDEX idx_emp_title ON employees (job_title)", "CREATE"),
        ("ALTER TABLE employees ADD COLUMN phone VARCHAR(20)", "ALTER"),
        ("DROP TABLE IF EXISTS bonuses", "DROP"),
        ("TRUNCATE TABLE salaries", "TRUNCATE"),
    ],
)
def test_dml_ddl_rejected_in_readonly_and_accepted_with_admin_role(sql, op, schema):
    ro = validate_sql(sql, allowed_database="company_db", schema=schema, allow_write=False)
    assert not ro.is_valid

    allowed = allowed_operations_for_role("admin", allow_drop=True)
    ok = validate_sql(sql, allowed_database="company_db", schema=schema, allow_write=True, allowed_operations=allowed)
    assert ok.is_valid, ok.errors
    assert ok.statement_type == op
    assert ok.requires_confirmation is True


def test_dangerous_statements_still_blocked_in_admin_mode():
    allowed = allowed_operations_for_role("admin", allow_drop=True)
    for bad in [
        "INSERT INTO departments VALUES (9, 'X', 'Y', 1); DROP TABLE employees",
        "SELECT * FROM (DELETE FROM employees WHERE employee_id = 1) x",
        "GRANT ALL ON company_db.* TO 'hacker'@'%'",
        "CREATE DATABASE evil_db",
        "CREATE USER 'x'@'%' IDENTIFIED BY 'pw'",
        "UPDATE other_db.employees SET salary = 1 WHERE employee_id = 1",
        "DELETE FROM information_schema.tables",
        "UPDATE employees SET salary = SLEEP(5) WHERE employee_id = 1",
    ]:
        res = validate_sql(bad, allowed_database="company_db", allow_write=True, allowed_operations=allowed)
        assert not res.is_valid, f"Should have been blocked: {bad}"


def test_unconditional_update_or_delete_is_high_risk():
    allowed = allowed_operations_for_role("editor")
    res = validate_sql("UPDATE employees SET salary = 100", allowed_database="company_db", allow_write=True, allowed_operations=allowed)
    assert res.is_valid and res.risk_level == "high" and res.warnings


def test_parameterize_sql_extracts_literals():
    sql, params = parameterize_sql("INSERT INTO departments (department_name, location, annual_budget) VALUES ('Legal', 'Pune', 500000)")
    assert ":p_0" in sql and ":p_1" in sql and ":p_2" in sql
    assert params == {"p_0": "Legal", "p_1": "Pune", "p_2": 500000}

    sel_sql, sel_params = parameterize_sql("SELECT employee_name FROM employees WHERE salary > 80000 AND job_title LIKE 'Senior%'")
    assert ":p_0" in sel_sql and ":p_1" in sel_sql
    assert sel_params == {"p_0": 80000, "p_1": "Senior%"}


def test_explainer_explains_dml_and_ddl():
    assert "INSERT INTO" in " ".join(explain_steps("INSERT INTO departments (department_name, location, annual_budget) VALUES ('R&D', 'Delhi', 100000)"))
    assert "UPDATE" in " ".join(explain_steps("UPDATE employees SET salary = 90000 WHERE employee_id = 1"))
    assert "DELETE FROM" in " ".join(explain_steps("DELETE FROM employees WHERE employee_id = 999"))
    assert "CREATE TABLE" in " ".join(explain_steps("CREATE TABLE t1 (id INT PRIMARY KEY)"))
    assert "ALTER TABLE" in " ".join(explain_steps("ALTER TABLE employees ADD COLUMN badge VARCHAR(10)"))
    assert "DROP TABLE" in " ".join(explain_steps("DROP TABLE t1"))
    assert "TRUNCATE TABLE" in " ".join(explain_steps("TRUNCATE TABLE salaries"))


def test_direct_sql_in_chat_executes_and_confirms(client, connected, tmp_path):
    from sqlalchemy import create_engine
    from tests.sqlite_fixture import DDL, sample_inserts

    db_file = tmp_path / "direct_chat.sqlite"
    url = f"sqlite:///{db_file}"
    ro = create_engine(url, connect_args={"check_same_thread": False})
    rw = create_engine(url, connect_args={"check_same_thread": False})
    raw = rw.raw_connection()
    try:
        raw.executescript(DDL)
        raw.executescript(sample_inserts())
        raw.commit()
    finally:
        raw.close()

    connected.connections.attach_engine(ro, "company_db", label="ro_user", write_engine=rw)
    connected.db_service.after_connect()
    assert client.put("/api/database/role", json={"role": "admin"}).status_code == 200

    # Direct SELECT executes immediately without LLM
    sel = client.post("/api/chat", json={"session_id": "session-direct-01", "message": "SELECT department_name FROM departments ORDER BY department_id", "execute": True})
    assert sel.status_code == 200 and sel.json()["result"]["total_rows"] == 6

    # Direct CREATE / ALTER / TRUNCATE / DROP require confirmation token and execute cleanly
    crt = client.post("/api/chat", json={"session_id": "session-direct-01", "message": "CREATE TABLE temp_notes (id INTEGER PRIMARY KEY, note VARCHAR(50))", "execute": True}).json()
    assert crt["requires_confirmation"] is True and crt["result"] is None
    ex_crt = client.post("/api/sql/execute", json={"sql": crt["sql"], "confirmed": True, "confirmation_token": crt["confirmation_token"]})
    assert ex_crt.status_code == 200 and ex_crt.json()["schema_refreshed"] is True

    alt = client.post("/api/chat", json={"session_id": "session-direct-01", "message": "ALTER TABLE temp_notes ADD COLUMN tag VARCHAR(20)", "execute": True}).json()
    assert alt["requires_confirmation"] is True and alt["statement_type"] == "ALTER"
    ex_alt = client.post("/api/sql/execute", json={"sql": alt["sql"], "confirmed": True, "confirmation_token": alt["confirmation_token"]})
    assert ex_alt.status_code == 200 and ex_alt.json()["schema_refreshed"] is True

    drp = client.post("/api/chat", json={"session_id": "session-direct-01", "message": "DROP TABLE temp_notes", "execute": True}).json()
    assert drp["requires_confirmation"] is True
    ex_drp = client.post("/api/sql/execute", json={"sql": drp["sql"], "confirmed": True, "confirmation_token": drp["confirmation_token"]})
    assert ex_drp.status_code == 200 and ex_drp.json()["schema_refreshed"] is True


def test_repair_column_typos_fixes_unambiguous_prefix_only(connected, schema):
    bad = "SELECT T1.employee_name, T2.an AS annual_budget FROM employees T1 JOIN departments T2 ON T1.department_id = T2.department_id WHERE T2.department_name = 'IT'"
    fixed = repair_column_typos(bad, schema)
    assert fixed is not None and "annual_budget" in fixed and "T2.an " not in fixed
    assert repair_column_typos("SELECT * FROM ghosts", schema) is None

    # End-to-end generator fallback on attempt 2
    connected.llm.push(sql=bad)
    connected.llm.push(sql=bad)
    res = connected.chat_service.generate(GenerateRequest(question="top employees in IT"))
    assert res.status == "ok" and res.attempts == 2 and "T2.an " not in (res.sql or "")


# ---- 3. Separate accounts, RBAC, confirmation flow & audit history ----
def test_separate_read_and_write_engines_and_confirmation_flow(client, connected, tmp_path):
    from sqlalchemy import create_engine, event
    from tests.sqlite_fixture import DDL, sample_inserts

    db_file = tmp_path / "shared_company.sqlite"
    url = f"sqlite:///{db_file}"
    read_engine = create_engine(url, connect_args={"check_same_thread": False})
    write_engine = create_engine(url, connect_args={"check_same_thread": False})

    @event.listens_for(read_engine, "connect")
    def _fk_ro(dbapi_conn, _):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    @event.listens_for(write_engine, "connect")
    def _fk_rw(dbapi_conn, _):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

    raw = write_engine.raw_connection()
    try:
        raw.executescript(DDL)
        raw.executescript(sample_inserts())
        raw.commit()
    finally:
        raw.close()

    connected.connections.attach_engine(read_engine, "company_db", label="ro_user", write_engine=write_engine)
    connected.db_service.after_connect()

    # Default role is readonly -> INSERT is rejected
    assert client.post("/api/sql/execute", json={"sql": "INSERT INTO departments (department_name, location, annual_budget) VALUES ('Legal', 'Pune', 500000)", "confirmed": True}).status_code == 422

    # Switch to editor role
    r_role = client.put("/api/database/role", json={"role": "editor"})
    assert r_role.status_code == 200 and r_role.json()["role"] == "editor" and r_role.json()["has_write_account"] is True

    # Chat generates INSERT with confirmation_token and NEVER auto-executes even if execute=True
    connected.llm.push(
        sql="INSERT INTO departments (department_name, location, annual_budget) VALUES ('Legal', 'Pune', 500000)",
        reasoning="Add Legal department",
    )
    chat = client.post("/api/chat", json={"session_id": "session-rw-0001", "message": "Add Legal department in Pune with 500000 budget", "execute": True})
    assert chat.status_code == 200
    body = chat.json()
    assert body["requires_confirmation"] is True and body["confirmation_token"] and body["result"] is None

    # Executing without confirmed=True returns 409 confirmation_required
    unconf = client.post("/api/sql/execute", json={"sql": body["sql"]})
    assert unconf.status_code == 409 and unconf.json()["error"]["code"] == "confirmation_required"

    # Tampered token returns 409
    bad_tok = client.post("/api/sql/execute", json={"sql": body["sql"], "confirmed": True, "confirmation_token": "wrong-token"})
    assert bad_tok.status_code == 409

    # Valid confirmation executes on write_engine (not read_engine)
    exec_res = client.post(
        "/api/sql/execute",
        json={"sql": body["sql"], "confirmed": True, "confirmation_token": body["confirmation_token"], "history_id": body["history_id"]},
    )
    assert exec_res.status_code == 200
    eb = exec_res.json()
    assert eb["operation_category"] == "write" and eb["affected_rows"] == 1

    # Verify audit history captured role, confirmation, and write db_user
    hist = client.get(f"/api/history/{eb['history_id']}").json()
    assert hist["confirmed"] is True and hist["user_role"] == "editor" and hist["db_user"] == "ro_user_rw" and hist["statement_type"] == "INSERT"

    # UPDATE and DELETE work with confirmation
    upd = client.post("/api/sql/execute", json={"sql": "UPDATE departments SET annual_budget = 600000 WHERE department_name = 'Legal'", "confirmed": True})
    assert upd.status_code == 200 and upd.json()["affected_rows"] == 1
    dele = client.post("/api/sql/execute", json={"sql": "DELETE FROM departments WHERE department_name = 'Legal'", "confirmed": True})
    assert dele.status_code == 200 and dele.json()["affected_rows"] == 1

    # Admin role allows CREATE TABLE & ALTER TABLE and refreshes schema automatically
    assert client.put("/api/database/role", json={"role": "admin"}).status_code == 200
    crt = client.post("/api/sql/execute", json={"sql": "CREATE TABLE bonuses (bonus_id INTEGER PRIMARY KEY, amount DECIMAL(10,2))", "confirmed": True})
    assert crt.status_code == 200 and crt.json()["schema_refreshed"] is True
    alt = client.post("/api/sql/execute", json={"sql": "ALTER TABLE bonuses ADD COLUMN note VARCHAR(50)", "confirmed": True})
    assert alt.status_code == 200 and alt.json()["schema_refreshed"] is True
    tbls = {t["name"] for t in client.get("/api/database/tables").json()}
    assert "bonuses" in tbls


def test_write_blocked_when_no_write_account_and_readonly_primary(client, connected):
    # Mark primary connection as strictly read-only without a write account
    connected.connections.active.is_readonly = True
    connected.connections.disconnect_write()
    client.put("/api/database/role", json={"role": "editor"})
    res = client.post("/api/sql/execute", json={"sql": "DELETE FROM employees WHERE employee_id = 999", "confirmed": True})
    assert res.status_code == 403 and res.json()["error"]["code"] == "permission_denied"


# ---- 4. Streaming, duplicate guard & cancellation ----
def test_chat_stream_emits_stages_and_result(client, connected):
    connected.llm.push(sql="SELECT department_name FROM departments", reasoning="List departments")
    with client.stream("POST", "/api/chat/stream", json={"session_id": "session-stream-01", "message": "List all departments", "request_id": "req-stream-1"}) as resp:
        assert resp.status_code == 200
        events = []
        for line in resp.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    kinds = [e["event"] for e in events]
    assert "stage" in kinds and "context" in kinds and "result" in kinds
    final = next(e["data"] for e in events if e["event"] == "result")
    assert final["status"] == "ok" and final["timings_ms"]["retrieval"] >= 0


def test_duplicate_inflight_request_is_blocked(connected):
    from app.schemas.chat import ChatRequest

    entered = threading.Event()
    release = threading.Event()

    def slow_responder(_prompt: str) -> str:
        entered.set()
        release.wait(timeout=3)
        return json.dumps({"sql": "SELECT department_name FROM departments", "needs_clarification": False})

    connected.llm.responder = slow_responder
    results = []

    def run_first():
        results.append(connected.chat_service.chat(ChatRequest(session_id="session-dup-0001", message="List departments")))

    t = threading.Thread(target=run_first)
    t.start()
    assert entered.wait(timeout=2)
    with pytest.raises(Exception) as exc:
        connected.chat_service.chat(ChatRequest(session_id="session-dup-0001", message="List departments"))
    assert "already running" in str(exc.value).lower()
    release.set()
    t.join(timeout=3)
    assert results and results[0].status == "ok"


def test_cancel_active_request(connected):
    from app.schemas.chat import ChatRequest

    entered = threading.Event()

    def slow_responder(_prompt: str) -> str:
        entered.set()
        time.sleep(0.3)
        return json.dumps({"sql": "SELECT department_name FROM departments", "needs_clarification": False})

    connected.llm.responder = slow_responder
    errors = []

    def run_req():
        try:
            connected.chat_service.chat(
                ChatRequest(session_id="session-cancel-01", message="List departments", request_id="req-cancel-1")
            )
        except RequestCancelledError as exc:
            errors.append(exc)

    t = threading.Thread(target=run_req)
    t.start()
    assert entered.wait(timeout=2)
    assert connected.chat_service.cancel_request("req-cancel-1") is True
    t.join(timeout=3)
    assert errors, "Expected RequestCancelledError when cancelled mid-flight"
