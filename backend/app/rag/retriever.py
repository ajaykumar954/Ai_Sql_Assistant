"""Hybrid schema + documentation retrieval with reranking, deduplication, and caching.

Retrieval strategy:
  * Query embedding is computed at most once per request (with LRU caching in CachedEmbeddings).
  * Dense vector similarity over per-table schema documents (ChromaDB, cosine, filtered by database_name).
  * Lexical + column + sample-value scoring over the connected database's SchemaInfo.
  * Weighted hybrid fusion + reranking + adaptive relevance cutoff to avoid stuffing irrelevant tables.
  * Shortest foreign-key join-path expansion (adds bridge tables like employee_projects), capped by MAX_SCHEMA_TABLES.
  * In-memory schema/relationship rendering cache keyed by (database, fingerprint) to avoid repeated ChromaDB get() calls.
  * Relevance-thresholded, deduplicated SQL documentation/examples retrieval (reusing the same query vector, skipped for simple SQL).
"""
from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

from app.config import Settings
from app.database.schema_loader import compact_table_text, relationship_to_text, table_to_text
from app.rag.document_loader import GLOBAL_DB, KNOWLEDGE_TYPES, TYPE_SCHEMA_TABLE
from app.rag.vector_store import VectorStore, and_filter
from app.schemas.database import SchemaInfo, TableInfo

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "by", "for", "from", "get", "give", "has", "have",
    "how", "in", "is", "it", "list", "many", "me", "more", "most", "much", "name", "names",
    "of", "on", "or", "per", "show", "tell", "than", "that", "the", "their", "them", "these",
    "this", "those", "to", "top", "what", "when", "where", "which", "who", "with", "all",
    "each", "every", "find", "record", "records", "row", "rows", "table", "tables", "data",
}


@dataclass
class RetrievedContext:
    tables: List[str] = field(default_factory=list)
    schema_text: str = ""
    compact_schema_text: str = ""
    relationships_text: str = ""
    documentation_text: str = ""
    sources: List[Dict[str, Any]] = field(default_factory=list)
    timings_ms: Dict[str, float] = field(default_factory=dict)
    cache_hit: bool = False


def _stem(word: str) -> str:
    w = word.lower()
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]
    return w


def _tokens(text: str) -> Set[str]:
    return {_stem(t) for t in re.findall(r"[A-Za-z0-9]+", text)}


def _content_tokens(text: str) -> Set[str]:
    return {t for t in _tokens(text) if len(t) > 1 and t not in _STOPWORDS}


def name_mentioned(question: str, table_name: str) -> bool:
    """True when every word-part of the table name appears (stemmed) in the question."""
    q = _tokens(question)
    parts = [_stem(p) for p in re.split(r"[_\W]+", table_name) if len(p) > 2]
    return bool(parts) and all(p in q for p in parts)


def _lexical_table_score(question: str, table: TableInfo) -> Tuple[float, str]:
    """Score how strongly a question lexically references a table, its columns, or its sample values."""
    q_tokens = _content_tokens(question)
    q_raw_tokens = set(re.findall(r"[A-Za-z0-9]+", question))
    q_lower = question.lower()
    if not q_tokens and not q_raw_tokens:
        return 0.0, ""

    if name_mentioned(question, table.name):
        return 1.0, "name_match"

    score = 0.0
    reason = ""

    # Partial table name parts
    t_parts = [_stem(p) for p in re.split(r"[_\W]+", table.name) if len(p) > 2]
    if t_parts:
        part_hits = sum(1 for p in t_parts if p in q_tokens)
        if part_hits:
            score = max(score, 0.35 * (part_hits / len(t_parts)))
            reason = "lexical"

    # Column name matches (skip FK/PK *_id surrogate columns so FKs don't falsely boost unrelated tables)
    col_hits = 0
    fk_cols = {c for fk in table.foreign_keys for c in fk.columns}
    for col in table.columns:
        if col.primary_key or col.name in fk_cols or col.name.lower().endswith("_id"):
            continue
        c_parts = [_stem(p) for p in re.split(r"[_\W]+", col.name) if len(p) > 2]
        if not c_parts:
            continue
        if all(p in q_tokens for p in c_parts):
            col_hits += 1
            score = max(score, 0.55 if len(c_parts) >= 2 else 0.42)
            reason = reason or "column_match"
        elif any(p in q_tokens for p in c_parts):
            score = max(score, 0.25)
            reason = reason or "column_match"

    if col_hits >= 2:
        score = min(0.85, score + 0.1 * (col_hits - 1))

    # Sample value matches (high signal for filter values like 'Hyderabad', 'CRM Rollout', 'IT', 'Active')
    for col in table.columns:
        for val in col.sample_values:
            v = val.strip()
            if not v:
                continue
            if len(v) <= 2:
                # Short codes like 'IT', 'HR': require exact uppercase word token match
                if v.isupper() and re.search(rf"(?<![A-Za-z0-9]){re.escape(v)}(?![A-Za-z0-9])", question):
                    score = max(score, 0.8)
                    reason = "value_match"
            else:
                if re.search(rf"(?<![A-Za-z0-9]){re.escape(v.lower())}(?![A-Za-z0-9])", q_lower):
                    score = max(score, 0.85)
                    reason = "value_match"

    return round(min(1.0, score), 4), reason


def join_path_tables(selected: List[str], schema: SchemaInfo, limit: int) -> List[str]:
    """Add bridge tables so every selected table is connected through foreign keys."""
    graph: Dict[str, Set[str]] = {}
    bridge_tables = {
        table.name
        for table in schema.tables
        if len(table.foreign_keys) > 1
        and set(table.primary_key) >= {column for fk in table.foreign_keys for column in fk.columns}
    }
    for rel in schema.relationships:
        graph.setdefault(rel.from_table, set()).add(rel.to_table)
        graph.setdefault(rel.to_table, set()).add(rel.from_table)
    result = list(dict.fromkeys(selected))
    if len(result) < 2:
        return result
    connected = {result[0]}
    for target in result[1:]:
        if target in connected:
            continue
        queue = deque([[target]])
        seen = {target}
        path: Optional[List[str]] = None
        while queue and path is None:
            current = queue.popleft()
            for nxt in sorted(graph.get(current[-1], ()), key=lambda name: (name not in bridge_tables, name)):
                if nxt in seen:
                    continue
                if nxt in connected:
                    path = current + [nxt]
                    break
                seen.add(nxt)
                queue.append(current + [nxt])
        if path and len(path) <= 4:
            for node in path:
                if node not in result and len(result) < limit:
                    result.append(node)
                connected.add(node)
        else:
            connected.add(target)
    return result[:limit]


def _jaccard(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


class Retriever:
    def __init__(self, settings: Settings, store: VectorStore):
        self._settings = settings
        self._store = store
        self._cache_lock = threading.Lock()
        self._retrieval_cache: OrderedDict[Tuple[Any, ...], Tuple[float, RetrievedContext]] = OrderedDict()
        self._schema_render_cache: Dict[Tuple[str, str], Tuple[Dict[str, str], Dict[str, str], List[Tuple[str, str, str]]]] = {}

    def invalidate_cache(self) -> None:
        with self._cache_lock:
            self._retrieval_cache.clear()
            self._schema_render_cache.clear()

    def _rendered_schema(self, schema: SchemaInfo) -> Tuple[Dict[str, str], Dict[str, str], List[Tuple[str, str, str]]]:
        key = (schema.database, schema.fingerprint)
        with self._cache_lock:
            cached = self._schema_render_cache.get(key)
        if cached is not None:
            return cached
        full_texts = {t.name: table_to_text(t, schema.database) for t in schema.tables}
        compact_texts = {t.name: compact_table_text(t, schema.database) for t in schema.tables}
        rel_items = [(r.from_table, r.to_table, relationship_to_text(r, schema.database)) for r in schema.relationships]
        val = (full_texts, compact_texts, rel_items)
        with self._cache_lock:
            if len(self._schema_render_cache) > 16:
                self._schema_render_cache.clear()
            self._schema_render_cache[key] = val
        return val

    def retrieve(
        self,
        question: str,
        schema: SchemaInfo,
        *,
        schema_top_k: Optional[int] = None,
        docs_top_k: Optional[int] = None,
    ) -> RetrievedContext:
        total_started = time.perf_counter()
        s = self._settings
        db = schema.database
        k_schema = schema_top_k or s.schema_top_k
        k_docs = s.docs_top_k if docs_top_k is None else docs_top_k
        norm_q = re.sub(r"\s+", " ", question.strip().lower())
        store_version = getattr(self._store, "version", self._store.count())
        cache_key = (db, schema.fingerprint, norm_q, k_schema, k_docs, store_version)

        if s.retrieval_cache_ttl_seconds > 0:
            with self._cache_lock:
                entry = self._retrieval_cache.get(cache_key)
                if entry is not None:
                    ts, ctx = entry
                    if (time.monotonic() - ts) <= s.retrieval_cache_ttl_seconds:
                        self._retrieval_cache.move_to_end(cache_key)
                        elapsed = round((time.perf_counter() - total_started) * 1000, 2)
                        return RetrievedContext(
                            tables=list(ctx.tables),
                            schema_text=ctx.schema_text,
                            compact_schema_text=ctx.compact_schema_text,
                            relationships_text=ctx.relationships_text,
                            documentation_text=ctx.documentation_text,
                            sources=list(ctx.sources),
                            timings_ms={"cache_lookup": elapsed, "total": elapsed},
                            cache_hit=True,
                        )
                    del self._retrieval_cache[cache_key]

        timings: Dict[str, float] = {}
        valid_tables = {t.name: t for t in schema.tables}
        if not valid_tables:
            return RetrievedContext(timings_ms={"total": round((time.perf_counter() - total_started) * 1000, 2)})

        # 1. Compute query embedding ONCE and reuse for both schema and documentation search.
        t_emb = time.perf_counter()
        query_vec = self._store.embed_query(question)
        timings["embedding"] = round((time.perf_counter() - t_emb) * 1000, 2)

        # 2. Vector search over table documents (fetch extra candidates for reranking)
        t_vec = time.perf_counter()
        table_filter = and_filter({"database_name": db}, {"document_type": TYPE_SCHEMA_TABLE})
        candidate_k = min(len(valid_tables), max(k_schema * 2, 6)) if s.enable_reranking else k_schema
        scored = self._store.search_by_vector(query_vec, candidate_k, table_filter)
        timings["vector_search"] = round((time.perf_counter() - t_vec) * 1000, 2)

        vector_scores: Dict[str, float] = {}
        for doc, rel in scored:
            name = doc.metadata.get("table_name", "")
            # Ensure retrieved schema strictly matches the connected database's live tables.
            if name in valid_tables and name not in vector_scores:
                vector_scores[name] = max(0.0, float(rel))

        # 3. Hybrid scoring + lexical/value reranking
        t_rerank = time.perf_counter()
        alpha = s.hybrid_alpha
        lexical_scores: Dict[str, float] = {}
        lexical_reasons: Dict[str, str] = {}
        combined_scores: Dict[str, float] = {}

        for name, table in valid_tables.items():
            lex, reason = _lexical_table_score(question, table)
            lexical_scores[name] = lex
            lexical_reasons[name] = reason
            vec = vector_scores.get(name, 0.0)
            if name in vector_scores or lex > 0.0:
                if s.enable_reranking:
                    comb = alpha * vec + (1.0 - alpha) * lex
                    if lex >= 0.8:
                        comb = max(comb, lex)
                else:
                    comb = 1.0 if reason == "name_match" else vec
                combined_scores[name] = round(comb, 4)

        ranked = sorted(combined_scores.items(), key=lambda kv: (-kv[1], kv[0]))
        top_score = ranked[0][1] if ranked else 0.0
        cutoff = max(s.schema_min_relevance, top_score * 0.58)

        selected: List[str] = []
        final_scores: Dict[str, float] = {}
        final_via: Dict[str, str] = {}

        for name, score in ranked:
            lex = lexical_scores.get(name, 0.0)
            reason = lexical_reasons.get(name, "")
            keep = (
                len(selected) < k_schema
                and (score >= cutoff or lex >= 0.75 or len(selected) == 0)
            )
            if keep:
                selected.append(name)
                final_scores[name] = score
                if reason in ("name_match", "value_match", "column_match") and name in vector_scores:
                    final_via[name] = "hybrid"
                elif reason:
                    final_via[name] = reason
                else:
                    final_via[name] = "vector"

        # If nothing passed, include top vector candidates up to min(2, k_schema) so LLM can see schema or clarify
        if not selected and scored:
            for doc, rel in scored[: min(2, k_schema)]:
                name = doc.metadata.get("table_name", "")
                if name in valid_tables and name not in selected:
                    selected.append(name)
                    final_scores[name] = round(float(rel), 4)
                    final_via[name] = "vector"

        # 4. Foreign-key join-path expansion (adds bridge tables cleanly)
        final = join_path_tables(selected, schema, min(s.max_schema_tables, max(len(selected) + 2, k_schema)))
        timings["reranking"] = round((time.perf_counter() - t_rerank) * 1000, 2)

        # 5. Render schema & relationship text from cached SchemaInfo (zero redundant Chroma get() calls)
        full_texts, compact_texts, rel_items = self._rendered_schema(schema)
        ordered = [t.name for t in schema.tables if t.name in final]
        rel_texts = [text for f_tbl, t_tbl, text in rel_items if f_tbl in ordered and t_tbl in ordered]

        sources: List[Dict[str, Any]] = []
        for name in ordered:
            via = final_via.get(name, "join_path")
            sources.append(
                {
                    "type": TYPE_SCHEMA_TABLE,
                    "name": name,
                    "table_name": name,
                    "relevance": final_scores.get(name),
                    "via": via,
                    "preview": full_texts[name][:160],
                }
            )

        # 6. Documentation / examples (reusing query_vec, deduplicated & reranked)
        doc_texts: List[str] = []
        if k_docs > 0:
            t_docs = time.perf_counter()
            doc_filter = and_filter({"document_type": {"$in": KNOWLEDGE_TYPES}}, {"database_name": {"$in": [db, GLOBAL_DB]}})
            q_kw = _content_tokens(question)
            doc_hits = self._store.search_by_vector(query_vec, max(k_docs * 2, 4), doc_filter)
            reranked_docs = []
            for doc, rel in doc_hits:
                if rel < s.docs_min_relevance:
                    continue
                d_kw = _content_tokens(doc.page_content)
                kw_overlap = (len(q_kw & d_kw) / len(q_kw)) if q_kw else 0.0
                fused = round(0.75 * rel + 0.25 * kw_overlap, 4) if s.enable_reranking else rel
                reranked_docs.append((doc, fused, d_kw))
            reranked_docs.sort(key=lambda item: -item[1])

            seen_hashes: Set[str] = set()
            seen_token_sets: List[Set[str]] = []
            for doc, rel, d_kw in reranked_docs:
                norm_doc = re.sub(r"\s+", " ", doc.page_content).strip()
                h = hashlib.sha256(norm_doc.encode("utf-8")).hexdigest()[:24]
                if h in seen_hashes:
                    continue
                if any(_jaccard(d_kw, prev) > 0.82 for prev in seen_token_sets):
                    continue
                seen_hashes.add(h)
                seen_token_sets.append(d_kw)
                doc_texts.append(doc.page_content)
                sources.append(
                    {
                        "type": doc.metadata.get("document_type"),
                        "name": doc.metadata.get("document_name"),
                        "table_name": "",
                        "relevance": rel,
                        "via": "hybrid" if s.enable_reranking else "vector",
                        "preview": doc.page_content[:160],
                    }
                )
                if len(doc_texts) >= k_docs:
                    break
            timings["doc_retrieval"] = round((time.perf_counter() - t_docs) * 1000, 2)

        timings["total"] = round((time.perf_counter() - total_started) * 1000, 2)
        result = RetrievedContext(
            tables=ordered,
            schema_text="\n\n".join(full_texts[n] for n in ordered),
            compact_schema_text="\n\n".join(compact_texts[n] for n in ordered),
            relationships_text="\n".join(rel_texts),
            documentation_text="\n\n---\n\n".join(doc_texts),
            sources=sources,
            timings_ms=timings,
            cache_hit=False,
        )

        if s.retrieval_cache_ttl_seconds > 0:
            with self._cache_lock:
                self._retrieval_cache[cache_key] = (time.monotonic(), result)
                while len(self._retrieval_cache) > 256:
                    self._retrieval_cache.popitem(last=False)

        return result

    def search(self, query: str, top_k: int, document_type: Optional[str] = None, database: Optional[str] = None) -> List[Dict[str, Any]]:
        conds = []
        if document_type:
            conds.append({"document_type": document_type})
        if database:
            conds.append({"database_name": {"$in": [database, GLOBAL_DB]}})
        results = self._store.search(query, top_k, and_filter(*conds))
        return [{"content": d.page_content, "metadata": d.metadata, "relevance": rel} for d, rel in results]
