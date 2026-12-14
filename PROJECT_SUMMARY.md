# Project summary and verification report

**Status: fully implemented, only partially verified.** All requested modules, API routes, pages, scripts, tests, evaluation
assets and deployment files exist and are complete (no TODOs, placeholders or empty functions). The application has **not**
been started end-to-end because the build sandbox had no network and no MySQL/Ollama/Docker. Do not treat any "works"
claim below as stronger than its category.

## A. Executed and passed (real execution in the build sandbox)
| What | Result |
|---|---|
| `backend/tests/test_utils.py` (JSON-safe conversion, CSV formula-injection neutralisation, CSV BOM/quoting, filename and session-id validation, log redaction) run through a minimal pytest shim, with FastAPI stubbed only for its exception classes | 13 passed, 0 failed |
| History database (insert/update/search/stats/messages/delete/clear), real SQLite | passed |
| LLM-output parser (JSON, fenced JSON with braces inside strings, fenced SQL, bare SQL, prose question, list SQL, garbage), prompt templating, table-name matching with stemming, foreign-key join-path expansion, EXPLAIN-plan analysis and comparison - extracted from the real source files and executed | 19 checks passed |
| `database/schema.sql` and `sample_data.sql` split into statements (8 and 6) | passed |
| Sample data loaded into a SQLite twin: 6 departments, 24 employees, 10 projects, 43 assignments, 37 salary rows | 0 foreign-key violations; employees.salary equals the current salary record for all 24 |
| All 16 expected evaluation queries executed on that SQLite copy; results written to `evaluation/expected_results.{json,md}` | 16/16 ran (row counts 6,1,5,6,6,1,5,10,6,3,9,5,24,1,3,13) |
| Frontend utilities (chart suitability rules, chart data, summaries, formatting) run in Node | passed |
| Highlighter tokenizer regex run in Node on a sample query | passed |
| Server-side render with real React of all 7 pages, the layout, ResultView (incl. NULL cell and warning banner), ResultsTable (with and without rows), SqlBlock and OptimizationPanel; axios, react-router-dom, recharts and lucide-react were stubbed | 13/13 rendered without error (initial render only; effects and clicks not exercised) |

## B. Static checks only (no behaviour proven)
* `compileall` of all Python (backend, tests, scripts, evaluation) - syntax only.
* esbuild JSX/JS syntax parse of all 22 frontend files, and a bundle of the local module graph with third-party packages marked external.
* Python import resolution: every `from app... import name` in 58 files points at an existing module and top-level name.
* Frontend/backend contract: all 29 API calls in `api.js` match a backend route; all 23 endpoints required by the specification exist and are used by the UI.
* Dependency coverage: every third-party Python import is in `requirements.txt`; every frontend import is in `package.json`. The version ranges themselves are unverified.
* Scan: no TODO/FIXME, no empty files (besides `__init__.py`), no `pass`-only or empty functions.
* SQL security review: the validator (`backend/app/llm/sql_validator.py`) was read against the rejection list in the specification (36 test cases written in `tests/test_sql_validator.py`). **SQLGlot is not installed here, so the validator has never been run.**

## C. Not executed (dependencies or services unavailable)
* `pip install -r requirements.txt`, `npm install`, `vite build`, the FastAPI server, Swagger.
* The pytest suite except `test_utils.py` (76 test functions exist in total): SQL security, RAG, generation pipeline, API and database tests.
* SQLGlot parsing/validation behaviour, ChromaDB persistence and retrieval, sentence-transformers embeddings, LangChain APIs.
* Real Ollama generation; the actual quality of `qwen2.5-coder` on these questions; the evaluation metrics (none are reported).
* MySQL: connection, schema discovery, grant check, read-only transaction, query timeout, the integration tests.
* Real Recharts rendering, browser behaviour, responsive layout, dark theme, clipboard/download.
* Docker image builds and `docker compose up`.

## Known risks to check first on your machine
1. SQLGlot minor versions rename AST keys (e.g. `from` -> `from_`). The validator, explainer and optimizer use class lookups or accept both keys where known, but run `pytest backend/tests/test_sql_validator.py` first.
2. `langchain-chroma`, `langchain-ollama` and `chromadb` APIs move quickly; `pytest backend/tests/test_rag.py` exercises them with a fake embedding model.
3. Ollama JSON mode with small models can still return malformed output; the parser and one repair retry mitigate but cannot guarantee valid SQL.
4. Docker Desktop reaching a host-bound Ollama may need `OLLAMA_HOST=0.0.0.0`.
