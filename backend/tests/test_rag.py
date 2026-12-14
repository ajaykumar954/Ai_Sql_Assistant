"""RAG tests: ingestion, embeddings, ChromaDB persistence, de-duplication, schema + document retrieval.

They use a deterministic FakeEmbeddings model so no weights are downloaded; ChromaDB itself is real.
Retrieval *quality* with all-MiniLM-L6-v2 is measured by evaluation/evaluate.py, not here.
"""
from app.rag.document_loader import TYPE_SCHEMA_REL, TYPE_SCHEMA_TABLE, load_file, schema_documents
from app.rag.retriever import join_path_tables, name_mentioned
from app.rag.text_splitter import split_documents
from app.rag.vector_store import VectorStore
from tests.conftest import FakeEmbeddings


def test_fake_embeddings_dimension_and_similarity():
    e = FakeEmbeddings()
    a, b, c = e.embed_query("employee salary"), e.embed_query("salary of employees"), e.embed_query("project budget status")
    assert len(a) == FakeEmbeddings.DIM
    dot = lambda x, y: sum(p * q for p, q in zip(x, y))  # noqa: E731
    assert dot(a, b) > dot(a, c)


def test_document_loading_cleaning_and_splitting(settings, tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("# database: company_db\nHello\x00   world.\n\n\n\n" + ("Sentence about joins. " * 120), encoding="utf-8")
    docs = load_file(f, "sql_documentation")
    assert docs[0].metadata["database_name"] == "company_db" and "\x00" not in docs[0].page_content
    chunks = split_documents(docs, settings)
    assert len(chunks) > 1 and all(len(c.page_content) <= settings.chunk_size + 50 for c in chunks)
    assert chunks[0].metadata["chunk_index"] == 0 and chunks[0].metadata["chunk_count"] == len(chunks)


def test_ingestion_is_idempotent(connected):
    first = connected.pipeline.ingest_directory()
    assert first.chunks_skipped_duplicate > 0 and first.chunks_added == 0  # fixture already ingested once
    count = connected.vector_store.count()
    connected.pipeline.ingest_directory()
    assert connected.vector_store.count() == count


def test_chroma_persists_across_instances(connected, settings):
    before = connected.vector_store.count()
    assert before > 0
    reopened = VectorStore(settings, FakeEmbeddings())
    assert reopened.count() == before
    assert any(d["document_type"] == TYPE_SCHEMA_TABLE for d in reopened.list_documents())


def test_schema_documents_and_metadata(schema):
    docs = schema_documents(schema)
    tables = [d for d in docs if d.metadata["document_type"] == TYPE_SCHEMA_TABLE]
    rels = [d for d in docs if d.metadata["document_type"] == TYPE_SCHEMA_REL]
    assert len(tables) == 5 and len(rels) == len(schema.relationships)
    emp = next(d for d in tables if d.metadata["table_name"] == "employees")
    assert "employee_id" in emp.page_content and "Foreign key: employees.department_id -> departments.department_id" in emp.page_content
    assert emp.metadata["database_name"] == "company_db"


def test_schema_reindex_is_incremental_and_force_rebuilds(connected, schema):
    unchanged = connected.pipeline.index_schema(schema)
    assert unchanged.status == "unchanged" and unchanged.documents_added == 0
    forced = connected.pipeline.index_schema(schema, force=True)
    assert forced.status == "indexed" and forced.documents_added == forced.documents_total and forced.documents_removed > 0


def test_name_mentions_and_join_path(schema):
    assert name_mentioned("show all employees", "employees")
    assert name_mentioned("employees on each project", "employee_projects")
    assert not name_mentioned("show all employees", "employee_projects")
    path = join_path_tables(["employees", "projects"], schema, limit=8)
    assert "employee_projects" in path


def test_schema_retrieval_returns_needed_tables_and_relationships(connected, schema):
    ctx = connected.retriever.retrieve("Find the top 5 highest-paid employees in the IT department", schema)
    assert {"employees", "departments"} <= set(ctx.tables)
    assert "Table: employees" in ctx.schema_text and "employees.department_id = departments.department_id" in ctx.relationships_text
    assert any(s["type"] == TYPE_SCHEMA_TABLE for s in ctx.sources)


def test_retrieval_adds_bridge_table_for_many_to_many(connected, schema):
    ctx = connected.retriever.retrieve("Which employees work on the CRM Rollout project?", schema)
    assert {"employees", "projects", "employee_projects"} <= set(ctx.tables)


def test_documentation_retrieval_and_search(connected):
    results = connected.retriever.search("window functions RANK PARTITION BY", 3, document_type="sql_documentation", database="company_db")
    assert results and all(r["metadata"]["document_type"] == "sql_documentation" for r in results)
    assert all(0 <= abs(r["relevance"]) <= 1.0001 for r in results)


def test_other_databases_schema_is_not_retrieved(connected, schema):
    other = schema.model_copy(deep=True)
    other.database = "other_db"
    connected.pipeline.index_schema(other)
    ctx = connected.retriever.retrieve("employees salary", schema)
    assert "(database: other_db)" not in ctx.schema_text
