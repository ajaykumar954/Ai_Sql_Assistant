"""Evaluate the text-to-SQL pipeline against evaluation/questions.json.

Requires: MySQL with company_db loaded (database/schema.sql + sample_data.sql), Ollama running with the
configured model, and the Python dependencies installed. Connection settings come from .env (DB_*).

    python evaluation/evaluate.py [--questions evaluation/questions.json] [--limit N] [--out evaluation/results.json]

Nothing is simulated: if Ollama or MySQL is unreachable the script stops and reports that instead of printing scores.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, List, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import sqlglot  # noqa: E402
from pydantic import SecretStr  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.core.exceptions import AppError  # noqa: E402
from app.database.query_executor import execute_readonly  # noqa: E402
from app.dependencies import Container  # noqa: E402
from app.llm.sql_validator import validate_sql  # noqa: E402
from app.schemas.database import ConnectionRequest  # noqa: E402


def normalize_sql(sql: str) -> str:
    try:
        return sqlglot.parse_one(sql, read="mysql").sql(dialect="mysql", normalize=True, comments=False).lower()
    except Exception:  # noqa: BLE001
        return " ".join(sql.lower().replace(";", " ").split())


def canonical_rows(rows: Sequence[Sequence[Any]], ordered: bool) -> list:
    def cell(v: Any) -> Any:
        if isinstance(v, float):
            return round(v, 2)
        return v

    out = [tuple(cell(c) for c in r) for r in rows]
    return out if ordered else sorted(out, key=lambda r: tuple(str(c) for c in r))


def run(container: Container, sql: str, schema) -> Optional[Any]:
    result = validate_sql(sql, allowed_database=schema.database, schema=None, max_rows=container.settings.max_rows)
    if not result.is_valid or not result.normalized_sql:
        return None
    return execute_readonly(
        container.connections.engine, result.normalized_sql,
        max_rows=container.settings.max_rows, timeout_seconds=container.settings.query_timeout_seconds,
    )


def tables_in(sql: str) -> set:
    try:
        return {t.name.lower() for t in sqlglot.parse_one(sql, read="mysql").find_all(sqlglot.exp.Table)}
    except Exception:  # noqa: BLE001
        return set()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--questions", default=str(ROOT / "evaluation" / "questions.json"))
    ap.add_argument("--out", default=str(ROOT / "evaluation" / "results.json"))
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    settings = get_settings()
    container = Container(settings)
    llm_status = container.llm.status()
    if not llm_status["available"]:
        print(f"ABORTED: {llm_status['message']}\nNo scores were produced.", file=sys.stderr)
        return 2
    if not llm_status["model_installed"]:
        print(f"ABORTED: {llm_status['message']}\nNo scores were produced.", file=sys.stderr)
        return 2
    try:
        container.connections.connect(
            ConnectionRequest(host=settings.db_host, port=settings.db_port, username=settings.db_user,
                              password=SecretStr(settings.db_password), database=settings.db_name)
        )
    except AppError as exc:
        print(f"ABORTED: {exc.message}\nNo scores were produced.", file=sys.stderr)
        return 2
    status = container.db_service.after_connect()
    if status.indexing and status.indexing.status == "failed":
        print(f"ABORTED: schema indexing failed: {status.indexing.error}", file=sys.stderr)
        return 2
    container.pipeline.ingest_directory()
    schema = container.db_service.schema()

    questions: List[dict] = json.loads(Path(args.questions).read_text(encoding="utf-8"))
    if args.limit:
        questions = questions[: args.limit]

    records = []
    for q in questions:
        rec: dict = {"id": q["id"], "question": q["question"], "category": q.get("category")}
        started = time.perf_counter()
        relevant = {t.lower() for t in q.get("relevant_tables", [])}
        ctx = container.retriever.retrieve(q["question"], schema)
        retrieved = {t.lower() for t in ctx.tables}
        if relevant:
            hit = len(relevant & retrieved)
            rec["precision_at_k"] = hit / len(retrieved) if retrieved else 0.0
            rec["recall_at_k"] = hit / len(relevant)
        rec["retrieved_tables"] = ctx.tables
        try:
            outcome = container.generator.generate(q["question"], schema)
        except AppError as exc:
            rec.update(status="error", error=exc.message)
            records.append(rec)
            continue
        rec["status"] = outcome.status
        rec["generated_sql"] = outcome.sql
        rec["attempts"] = outcome.attempts
        if q.get("expect_clarification"):
            rec["clarification_correct"] = outcome.status in ("needs_clarification", "invalid_sql")
        else:
            rec["valid_sql"] = outcome.status == "ok"
            if outcome.status == "ok" and outcome.validation and outcome.validation.normalized_sql:
                gen_sql = outcome.validation.normalized_sql
                rec["exact_match"] = normalize_sql(gen_sql) == normalize_sql(q["expected_sql"])
                used = tables_in(gen_sql)
                rec["answer_relevance_proxy"] = len(relevant & used) / len(relevant) if relevant else 0.0
                try:
                    got = run(container, gen_sql, schema)
                    rec["executed"] = got is not None
                    expected = run(container, q["expected_sql"], schema)
                    if got is not None and expected is not None:
                        ordered = "order by" in q["expected_sql"].lower()
                        rec["execution_match"] = (
                            len(got.columns) == len(expected.columns)
                            and canonical_rows(got.rows, ordered) == canonical_rows(expected.rows, ordered)
                        )
                except AppError as exc:
                    rec["executed"] = False
                    rec["execution_error"] = exc.message
            else:
                rec.update(executed=False, exact_match=False, execution_match=False, answer_relevance_proxy=0.0)
        rec["seconds"] = round(time.perf_counter() - started, 1)
        records.append(rec)
        print(f"{rec['id']} [{rec.get('status')}] {rec['seconds']}s  {q['question']}")

    def mean(key: str, subset: List[dict]) -> Optional[float]:
        vals = [float(r[key]) for r in subset if key in r]
        return round(sum(vals) / len(vals), 4) if vals else None

    sql_qs = [r for r in records if "valid_sql" in r]
    metrics = {
        "questions_total": len(records),
        "questions_expecting_sql": len(sql_qs),
        "valid_sql_rate": mean("valid_sql", sql_qs),
        "query_execution_success_rate": mean("executed", sql_qs),
        "execution_accuracy": mean("execution_match", sql_qs),
        "exact_match_accuracy": mean("exact_match", sql_qs),
        "retrieval_precision_at_k": mean("precision_at_k", records),
        "retrieval_recall_at_k": mean("recall_at_k", records),
        "answer_relevance_proxy": mean("answer_relevance_proxy", sql_qs),
        "clarification_accuracy": mean("clarification_correct", records),
        "status_counts": dict(Counter(r.get("status") for r in records)),
    }
    report = {
        "model": container.llm.model, "embedding_model": settings.embedding_model,
        "schema_top_k": settings.schema_top_k, "metrics": metrics, "records": records,
        "definitions": {
            "execution_accuracy": "generated and expected SQL return the same rows (order-insensitive unless expected has ORDER BY); column names ignored",
            "exact_match_accuracy": "normalised SQL text equality via SQLGlot (strict; semantically equal SQL can differ)",
            "retrieval_precision_at_k": "|retrieved tables ∩ relevant tables| / |retrieved tables|, K = size of the retrieved table set",
            "retrieval_recall_at_k": "|retrieved ∩ relevant| / |relevant|",
            "answer_relevance_proxy": "share of the expected tables that the generated SQL actually references (NOT an LLM-judged score)",
        },
    }
    Path(args.out).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print("\n" + json.dumps(metrics, indent=2))
    print(f"Full report written to {args.out}")
    container.connections.disconnect()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
