# AI SQL Database Assistant (RAG + Text-to-SQL)

Ask questions or request authorized database operations in plain English. The app retrieves relevant schema and SQL knowledge from ChromaDB using **hybrid dense + lexical retrieval with reranking**, generates MySQL queries via a local LLM (Ollama) with **SSE streaming and real cancellation**, **validates every statement with SQLGlot AST on the backend**, enforces **role-based permissions and explicit confirmation for mutations**, and displays interactive paginated tables, charts, phase timings, and CSV exports.

## Contents
1. [Overview and objectives](#1-overview-problem-and-objectives) 2. [Features](#2-features) 3. [Stack](#3-technology-stack)
4. [Architecture](#4-architecture) 5. [Folder structure](#5-folder-structure) 6. [Windows quick start](#windows-quick-start)
7. [Docker](#docker-deployment) 8. [API](#api-documentation) 9. [How it works](#how-it-works-internally)
10. [Security](#sql-security-implementation) 11. [Testing & evaluation](#testing) 12. [Future work](#future-enhancements)

## 1. Overview, problem and objectives
**Problem.** Writing accurate SQL requires knowing exact table names, columns, foreign-key paths, and MySQL syntax. Raw LLM output can hallucinate identifiers or emit destructive SQL.
**Objectives.** (1) Ground SQL generation in the *connected* database's live schema via cached hybrid RAG, (2) enforce strict AST validation, least-privilege separate read/write accounts, and explicit user confirmation before any mutation, (3) run 100% locally (Ollama, HuggingFace `all-MiniLM-L6-v2`, ChromaDB), (4) provide live streaming progress, sub-stage latency profiling, and understandable errors.

## 2. Features
- **Database connection & RBAC**: Separate primary read-only account (`database/create_readonly_user.sql`) and optional least-privilege write account (`database/create_write_user.sql`), role-based access (`readonly`, `editor`, `admin`), cached schema discovery (tables, columns, types, PK/FK, indexes, sample values), and automatic schema refresh after DDL.
- **Optimized Hybrid RAG**: Single shared embedding model with thread-safe LRU `CachedEmbeddings`, structure-aware Q&A/paragraph chunking with deduplication, single-pass query embedding shared across schema & documentation searches, hybrid dense + lexical/column/sample-value scoring with reranking, FK join-path expansion (`employee_projects`), and TTL retrieval caching.
- **Natural Language to SQL & Streaming**: Live SSE progress (`POST /api/chat/stream`) across intent classification, retrieval, prompt construction, Ollama token streaming, AST validation, and explanation; duplicate in-flight request guard; configurable timeouts; real server-side cancellation (`POST /api/chat/cancel/{request_id}`).
- **Supported SQL Operations**: `SELECT`, `JOIN`, `GROUP BY`, aggregates, subqueries, CTEs (`WITH`), window functions, plus role-authorized & explicitly confirmed `INSERT`, `UPDATE`, `DELETE`, `CREATE TABLE`, and `ALTER TABLE`.
- **Interactive UI**: 7-page React dashboard with light/dark theme, live pipeline stage indicator, SQL confirmation panel for mutations, filterable/sortable/paginated results table, Bar/Line/Pie charts, summary cards, CSV export with formula-injection protection, `EXPLAIN` optimization panel, and audit history.

## 3. Technology stack
Backend: Python 3.11+, FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2, PyMySQL, Pandas, SQLGlot · RAG: LangChain (core, community, text-splitters, chroma, huggingface, ollama), sentence-transformers `all-MiniLM-L6-v2`, ChromaDB · LLM: Ollama (`qwen2.5-coder:7b` / `qwen2.5-coder:3b` / `llama3.2:3b`) · Frontend: React 18, Vite, Axios, React Router, Recharts, Lucide · DB: MySQL 8 · Tests: Pytest, HTTPX · Deploy: Docker, Docker Compose.

## 4. Architecture
```mermaid
flowchart LR
  U[User / React UI] -->|SSE + REST /api| API[FastAPI]
  API --> CS[Chat service]
  CS --> RET[Hybrid Retriever + Cache]
  RET <--> CH[(ChromaDB<br/>schema + docs)]
  CS --> LLM[Ollama Stream / Generate]
  LLM --> VAL[SQLGlot AST Validator + Parameterizer]
  VAL -->|SELECT| RO[Read-only Executor]
  VAL -->|Confirmed DML/DDL| RW[Write Executor]
  RO --> MY[(MySQL RO account)]
  RW --> MYW[(MySQL RW account)]
  CS --> HIS[(SQLite Audit History)]
  DISC[Cached Schema Discovery] --> MY
  DISC --> ING[RAG Pipeline] --> CH
```

## 5. Folder structure
```
ai-sql-assistant/
├── backend/app/{api,core,database,rag,llm,services,prompts,schemas,utils}, main.py, config.py, dependencies.py
├── backend/tests/            pytest suite (+ SQLite twin of company_db)
├── frontend/src/{components,pages,layouts,services,hooks,context,utils}
├── documents/                SQL knowledge (TXT) ingested into ChromaDB
├── database/                 schema.sql, sample_data.sql, create_readonly_user.sql, create_write_user.sql, docker-init-readonly.sh
├── evaluation/               questions.json, evaluate.py, README.md
├── scripts/                  setup_database.py, ingest_documents.py, check_environment.py
├── storage/{chroma,uploads}  persistent vector DB + uploaded files (git-ignored)
├── Dockerfile, docker-compose.yml, .env.example, .gitignore, LICENSE
```

## Windows quick start
Prerequisites: Python 3.11+, Node.js 20+, MySQL 8, Ollama. Commands are for **PowerShell** from the repository root.

**1. MySQL (sample database + read-only user + optional write user)**
```powershell
mysql -u root -p < database\schema.sql
mysql -u root -p < database\sample_data.sql
# edit passwords inside database\create_readonly_user.sql (and create_write_user.sql if needed), then:
mysql -u root -p < database\create_readonly_user.sql
mysql -u root -p < database\create_write_user.sql
```
(or `python scripts\setup_database.py --user root --readonly-user sql_assistant_ro` after setting `$env:READONLY_DB_PASSWORD`).

**2. Ollama**
```powershell
winget install Ollama.Ollama        # or download from https://ollama.com
ollama serve                         # skip if the Ollama tray app is already running
ollama pull qwen2.5-coder:7b         # or on 8 GB RAM / CPU: ollama pull llama3.2:3b
```

**3. Backend**
```powershell
copy .env.example .env               # edit DB_*, WRITE_DB_*, DEFAULT_USER_ROLE, OLLAMA_MODEL
cd backend
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1         # if blocked: Set-ExecutionPolicy -Scope Process Bypass
python -m pip install --upgrade pip
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt
python ..\scripts\check_environment.py
python ..\scripts\ingest_documents.py
uvicorn app.main:app --reload --port 8000
```
Swagger UI: http://localhost:8000/docs · health: http://localhost:8000/api/health

**4. Frontend (second PowerShell window)**
```powershell
cd frontend
npm install
npm run dev                          # http://localhost:5173 (proxies /api to port 8000)
npm run build                        # production build into frontend\dist
```

**5. Tests and evaluation**
```powershell
cd backend
pytest -q                                            # unit + API tests (SQLite twin, scripted LLM, real ChromaDB)
$env:TEST_MYSQL_HOST="localhost"; $env:TEST_MYSQL_USER="root"; $env:TEST_MYSQL_PASSWORD="..."; $env:TEST_MYSQL_DB="company_db"
pytest -q -m integration                             # real-MySQL tests
python ..\evaluation\evaluate.py                     # real model accuracy on questions.json (needs MySQL + Ollama)
```

## Docker deployment
Ollama runs on the host; Compose starts MySQL (sample data + SELECT-only user), the backend, and an nginx frontend:
```powershell
copy .env.example .env       # set MYSQL_ROOT_PASSWORD and READONLY_DB_PASSWORD
ollama serve                 # on host (set OLLAMA_HOST=0.0.0.0 if needed)
docker compose up --build
```
UI: http://localhost:8080 · API: http://localhost:8000/docs.

## API documentation
Interactive docs at `/docs`. Errors follow `{"error": {"code", "message", "details?"}}`.

| Group | Endpoints |
|---|---|
| Database & RBAC | `POST /api/database/{connect,test,disconnect,connect-write,disconnect-write}`, `PUT /api/database/role`, `GET /api/database/{status,schema,tables}` |
| RAG | `POST /api/rag/{ingest,upload,reindex,search}`, `GET /api/rag/documents`, `DELETE /api/rag/documents/{name}` |
| AI / SQL | `POST /api/chat`, `POST /api/chat/stream`, `POST /api/chat/cancel/{request_id}`, `GET/DELETE /api/chat/{session_id}`, `POST /api/sql/{generate,validate,execute,explain,optimize}` |
| History | `GET /api/history`, `GET/DELETE /api/history/{id}`, `DELETE /api/history` |
| Export | `POST /api/export/csv` |
| System | `GET /api/health`, `GET /api/models`, `PUT /api/models/llm`, `GET /api/stats` |

## How it works internally
**RAG pipeline.** `schema_loader` inspects tables, columns, keys, indexes, and bounded low-cardinality sample values, and renders compact + full table docs and relationship docs. `CachedEmbeddings` wraps the singleton `all-MiniLM-L6-v2` encoder with a thread-safe LRU cache. `text_splitter` preserves `Question:` / `SQL:` blocks in `sql_examples.txt` and deduplicates chunks. `Retriever` embeds the query once, performs dense ChromaDB search + lexical/column/sample-value scoring, applies hybrid fusion & reranking with adaptive relevance cutoffs, expands FK join paths, renders schema/relationships from an in-memory `(database, fingerprint)` cache, skips doc search for simple SQL, and caches retrieval results with a configurable TTL.

**Text-to-SQL & streaming.** `SQLGenerator` classifies intent (`read`, `complex_read`, `write`, `ddl`), builds a compact prompt (`prompts/sql_generation.txt`), streams tokens from Ollama (`/api/chat` with `keep_alive` and `num_predict`), parses JSON/fenced/bare SQL outputs, validates with SQLGlot + live schema checks, and performs one targeted repair retry if validation fails. Questions like "show all tables", "describe employees", or "explain table relationships" answer directly from cached schema metadata.

## SQL security implementation
Defense in depth:
1. **Separate database accounts**: read queries always run on the `SELECT`-only primary account (`create_readonly_user.sql`); confirmed write/DDL queries run on the dedicated least-privilege write account (`create_write_user.sql`, granting `SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER` on `company_db.*`).
2. **Role-based permissions**: `readonly` (`SELECT`/`WITH`/`UNION`), `editor` (adds `INSERT`/`UPDATE`/`DELETE`), `admin` (adds `CREATE TABLE`/`ALTER TABLE`, and `DROP TABLE` only if `ALLOW_DROP_OPERATIONS=true`).
3. **AST-based SQLGlot validation**: rejects multi-statement SQL, side-effect functions (`SLEEP`, `BENCHMARK`, `LOAD_FILE`, `GET_LOCK`), executable comments `/*! */`, optimizer hints `/*+ */`, user/session variables (`@var`/`@@var`), cross-database / system-schema access, and nested DML/DDL inside subqueries/CTEs.
4. **Explicit confirmation tokens**: `ChatService` issues a short-lived server-side confirmation token bound to the exact normalized SQL; `POST /api/sql/execute` refuses any mutation without `confirmed=true` (and valid token when issued by chat).
5. **Parameterized execution & audit history**: DML/WHERE literals are extracted into bound `:p_N` parameters via `parameterize_sql`, read queries run in `SET SESSION TRANSACTION READ ONLY` with `MAX_EXECUTION_TIME` and row caps, and `HistoryDB` records `statement_type`, `operation_category`, `confirmed`, `user_role`, `db_user`, `affected_rows`, `status`, and `duration_ms`.

## Testing
`backend/tests`:
- `test_sql_validator.py` — AST security validation, row clamping, placeholders, schema hallucination checks.
- `test_rag.py` — ingestion, deduplication, Chroma persistence, join paths, DB isolation.
- `test_generation.py` — intent/follow-up/session isolation, repair, clarification, explainer, optimizer.
- `test_database.py` — schema discovery, cache invalidation, executor, MySQL integration tests (`-m integration`).
- `test_api.py` — FastAPI endpoint contracts, pagination, CSV export, upload security.
- `test_enhancements.py` — embedding cache hits, structure-aware splitting, hybrid sample-value retrieval & TTL cache, DML/DDL validation & parameterization, separate read/write engines, RBAC, confirmation token enforcement, DDL schema refresh, SSE streaming, duplicate request guard, and request cancellation.
- `test_utils.py` — formatting, CSV injection protection, filename/session sanitization, log redaction.

## Future enhancements
Per-user authentication and encrypted credential vault; PostgreSQL dialect support; saved dashboards; query cost estimation before execution.
