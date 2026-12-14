"""API tests through FastAPI's TestClient. Database = SQLite twin, LLM = scripted, Chroma = real."""
import json


def test_health_and_models(client):
    h = client.get("/api/health")
    assert h.status_code == 200 and h.json()["database"]["connected"] is True
    m = client.get("/api/models").json()
    assert m["embedding"]["model"] == "sentence-transformers/all-MiniLM-L6-v2" and m["llm"]["configured_model"] == "fake-model"
    assert client.put("/api/models/llm", json={"model": "qwen2.5-coder:3b"}).json()["configured_model"] == "qwen2.5-coder:3b"
    assert client.put("/api/models/llm", json={"model": "bad model; rm -rf"}).status_code == 422


def test_database_endpoints(client):
    s = client.get("/api/database/status").json()
    assert s["connected"] and s["database"] == "company_db" and s["table_count"] == 5 and s["indexed_documents"] > 0
    assert "password" not in json.dumps(s).lower()
    schema = client.get("/api/database/schema").json()
    assert {t["name"] for t in schema["tables"]} >= {"employees", "departments"} and schema["relationships"]
    tables = client.get("/api/database/tables").json()
    assert {t["name"] for t in tables} == {"departments", "employees", "projects", "employee_projects", "salaries"}


def test_connect_endpoint_rejects_bad_input_and_unreachable_server(client):
    assert client.post("/api/database/test", json={"host": "bad host!", "username": "u", "password": "p", "database": "d"}).status_code == 422
    r = client.post("/api/database/connect", json={"host": "127.0.0.1", "port": 1, "username": "u", "password": "secret-pass", "database": "d", "connect_timeout": 1})
    assert r.status_code == 400 and r.json()["error"]["code"] == "database_connection_failed"
    assert "secret-pass" not in r.text


def test_endpoints_need_connection(disconnected_client):
    assert disconnected_client.get("/api/database/status").json()["connected"] is False
    r = disconnected_client.get("/api/database/schema")
    assert r.status_code == 409 and r.json()["error"]["code"] == "database_not_connected"
    assert disconnected_client.post("/api/sql/execute", json={"sql": "SELECT 1"}).status_code == 409


def test_validate_endpoint(client):
    ok = client.post("/api/sql/validate", json={"sql": "SELECT employee_name FROM employees"}).json()
    assert ok["is_valid"] and ok["normalized_sql"]
    bad = client.post("/api/sql/validate", json={"sql": "DROP TABLE employees"}).json()
    assert bad["is_valid"] is False and bad["errors"]
    assert client.post("/api/sql/validate", json={"sql": ""}).status_code == 422


def test_execute_endpoint_results_pagination_and_history(client):
    r = client.post("/api/sql/execute", json={"sql": "SELECT employee_id, employee_name, salary, hire_date FROM employees ORDER BY employee_id", "question": "all employees", "page": 2, "page_size": 10})
    assert r.status_code == 200
    body = r.json()
    assert body["columns"] == ["employee_id", "employee_name", "salary", "hire_date"]
    assert body["total_rows"] == 24 and body["page"] == 2 and body["row_count"] == 10 and body["total_pages"] == 3
    assert body["rows"][0][0] == 11 and isinstance(body["rows"][0][3], str) and body["duration_ms"] >= 0
    hist = client.get("/api/history").json()
    assert hist["total"] == 1 and hist["items"][0]["status"] == "success" and hist["items"][0]["question"] == "all employees"
    item = client.get(f"/api/history/{hist['items'][0]['id']}")
    assert item.status_code == 200


def test_execute_row_cap(client, connected):
    connected.settings.max_rows = 5
    r = client.post("/api/sql/execute", json={"sql": "SELECT employee_id FROM employees UNION SELECT department_id FROM departments"}).json()
    assert r["total_rows"] == 5 and r["truncated"] is True


def test_destructive_and_tricky_sql_is_rejected_at_execute(client):
    attacks = [
        "DROP TABLE employees", "DELETE FROM employees", "UPDATE employees SET salary = 0", "INSERT INTO departments VALUES (99,'x','y',1)",
        "SELECT 1; DROP TABLE employees", "WITH x AS (SELECT 1) DELETE FROM employees", "SELECT * FROM employees INTO OUTFILE '/tmp/x'",
        "SELECT SLEEP(5)", "SELECT 1 /*!50000 ; DROP TABLE employees */",
    ]
    for sql in attacks:
        r = client.post("/api/sql/execute", json={"sql": sql})
        assert r.status_code == 422 and r.json()["error"]["code"] == "sql_validation_failed", sql
    assert client.post("/api/sql/execute", json={"sql": "SELECT COUNT(*) FROM employees"}).json()["rows"][0][0] == 24  # data intact
    statuses = {i["status"] for i in client.get("/api/history").json()["items"]}
    assert "rejected" in statuses


def test_execute_allows_cte_and_subquery(client):
    cte = "WITH t AS (SELECT department_id, AVG(salary) AS a FROM employees GROUP BY department_id) SELECT department_id, a FROM t ORDER BY a DESC"
    sub = "SELECT employee_name FROM employees WHERE salary > (SELECT AVG(salary) FROM employees)"
    assert client.post("/api/sql/execute", json={"sql": cte}).status_code == 200
    assert client.post("/api/sql/execute", json={"sql": sub}).status_code == 200


def test_execute_database_error_is_reported_and_recorded(client):
    r = client.post("/api/sql/execute", json={"sql": "SELECT * FROM employees e JOIN nowhere n ON 1 = 1"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "query_execution_failed"
    assert client.get("/api/history").json()["items"][0]["status"] == "failed"


def test_explain_and_optimize_endpoints(client):
    e = client.post("/api/sql/explain", json={"sql": "SELECT employee_name FROM employees ORDER BY salary DESC LIMIT 3"}).json()
    assert e["steps"]
    o = client.post("/api/sql/optimize", json={"sql": "SELECT * FROM employees WHERE job_title = 'Recruiter'"}).json()
    assert any(i["code"] == "select_star" for i in o["issues"]) and o["index_suggestions"] and "Suggestions only" in o["note"]
    assert client.post("/api/sql/optimize", json={"sql": "DROP TABLE employees"}).status_code == 422


def test_chat_endpoint_generate_execute_and_history(client, connected):
    connected.llm.push(sql="SELECT department_name FROM departments ORDER BY department_name", reasoning="list departments")
    r = client.post("/api/chat", json={"session_id": "session-api-0001", "message": "List the departments", "execute": True})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["result"]["total_rows"] == 6 and body["explanation"]["steps"] and body["sources"]
    conv = client.get("/api/chat/session-api-0001").json()
    assert [m["role"] for m in conv["messages"]] == ["user", "assistant"]
    assert client.delete("/api/chat/session-api-0001").json()["deleted_messages"] == 2
    assert client.post("/api/chat", json={"session_id": "x", "message": "hi"}).status_code == 422


def test_chat_never_executes_invalid_generated_sql(client, connected):
    connected.llm.push(sql="DROP TABLE employees")
    connected.llm.push(sql="DROP TABLE employees")
    body = client.post("/api/chat", json={"session_id": "session-api-0002", "message": "wipe it", "execute": True}).json()
    assert body["status"] == "invalid_sql" and body["result"] is None
    assert client.post("/api/sql/execute", json={"sql": "SELECT COUNT(*) FROM employees"}).json()["rows"][0][0] == 24


def test_sql_generate_endpoint(client, connected):
    connected.llm.push(sql="SELECT SUM(budget) AS total FROM projects")
    body = client.post("/api/sql/generate", json={"question": "total project budget"}).json()
    assert body["status"] == "ok" and body["validation"]["normalized_sql"]


def test_history_search_delete_and_clear(client):
    for q in ("alpha", "beta"):
        client.post("/api/sql/execute", json={"sql": "SELECT 1 AS x", "question": q})
    items = client.get("/api/history", params={"q": "alpha"}).json()
    assert items["total"] == 1
    assert client.delete(f"/api/history/{items['items'][0]['id']}").status_code == 200
    assert client.delete("/api/history/99999").status_code == 404
    assert client.delete("/api/history").json()["deleted"] == 1
    assert client.get("/api/history").json()["total"] == 0


def test_csv_export_endpoint(client):
    r = client.post("/api/export/csv", json={"columns": ["a", "b"], "rows": [["=cmd|' /C calc'!A0", 1], ["ok", 2]], "filename": "../../evil name"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    disposition = r.headers["content-disposition"]
    assert ".." not in disposition and "/" not in disposition and disposition.endswith('.csv"')
    assert "'=cmd" in r.content.decode("utf-8-sig")
    assert client.post("/api/export/csv", json={"columns": ["a"], "rows": [[1, 2]]}).status_code == 400


def test_rag_upload_documents_search_reindex(client):
    r = client.post("/api/rag/upload", files={"file": ("my notes.txt", b"Fiscal year starts in April. Bonus policy: ten percent of salary.", "text/plain")})
    assert r.status_code == 201 and r.json()["document_name"] == "my_notes.txt" and r.json()["chunks_added"] >= 1
    docs = client.get("/api/rag/documents").json()
    assert any(d["document_name"] == "my_notes.txt" for d in docs["documents"]) and docs["stats"]["chunks"] > 0
    hits = client.post("/api/rag/search", json={"query": "bonus policy", "top_k": 3, "document_type": "uploaded"}).json()
    assert hits["results"] and "Bonus" in hits["results"][0]["content"]
    assert client.post("/api/rag/ingest", json={}).status_code == 200
    again = client.post("/api/rag/reindex", json={"include_documents": False}).json()
    assert again["schema"]["status"] == "indexed"


def test_rag_upload_restrictions(client):
    assert client.post("/api/rag/upload", files={"file": ("x.exe", b"MZ...", "application/octet-stream")}).status_code == 400
    assert client.post("/api/rag/upload", files={"file": ("fake.pdf", b"not a pdf", "application/pdf")}).status_code == 400
    assert client.post("/api/rag/upload", files={"file": ("empty.txt", b"", "text/plain")}).status_code == 400
    assert client.post("/api/rag/upload", files={"file": ("bin.txt", b"\x00\x01\x02", "text/plain")}).status_code == 400
    big = b"a" * (6 * 1024 * 1024)
    assert client.post("/api/rag/upload", files={"file": ("big.txt", big, "text/plain")}).status_code == 413
    r = client.post("/api/rag/upload", files={"file": ("../../etc/passwd.txt", b"hello world", "text/plain")})
    assert r.status_code == 201 and "/" not in r.json()["document_name"] and ".." not in r.json()["document_name"]


def test_error_bodies_are_structured(client):
    r = client.get("/api/history/abc")
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_request"
    assert client.get("/api/does-not-exist").status_code == 404
