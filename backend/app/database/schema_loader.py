"""Schema discovery via SQLAlchemy inspection, plus text renderers used for RAG indexing."""
from __future__ import annotations

import hashlib
import json
import logging
from typing import List

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.types import Enum as SAEnum, String as SAString

from app.core.exceptions import SchemaDiscoveryError
from app.core.security import sanitize_untrusted_value
from app.schemas.database import (
    ColumnInfo,
    ForeignKeyInfo,
    IndexInfo,
    RelationshipInfo,
    SchemaInfo,
    TableInfo,
    TableSummary,
)

logger = logging.getLogger(__name__)

MAX_SAMPLE_VALUES = 10
MAX_SAMPLE_COLUMNS = 60


def _type_str(engine: Engine, col_type) -> str:
    try:
        return str(col_type.compile(dialect=engine.dialect))
    except Exception:  # noqa: BLE001 - exotic types fall back to their repr
        return str(col_type)


def _sample_values(engine: Engine, table: str, column: str) -> List[str]:
    """Distinct values for a low-cardinality text column (bounded, sanitised, optional)."""
    q = engine.dialect.identifier_preparer.quote
    sql = f"SELECT DISTINCT {q(column)} FROM {q(table)} WHERE {q(column)} IS NOT NULL LIMIT {MAX_SAMPLE_VALUES + 1}"
    try:
        with engine.connect() as conn:
            values = [r[0] for r in conn.execute(text(sql))]
    except SQLAlchemyError:
        return []
    if len(values) > MAX_SAMPLE_VALUES:  # high cardinality: not useful as an enumeration
        return []
    return [sanitize_untrusted_value(v) for v in values]


def discover_schema(engine: Engine, database: str, sample_values: bool = True) -> SchemaInfo:
    try:
        inspector = inspect(engine)
        tables: List[TableInfo] = []
        relationships: List[RelationshipInfo] = []
        sampled = 0
        for tname in sorted(inspector.get_table_names()):
            pk = list(inspector.get_pk_constraint(tname).get("constrained_columns") or [])
            columns: List[ColumnInfo] = []
            for col in inspector.get_columns(tname):
                ctype = col["type"]
                samples: List[str] = []
                if (
                    sample_values
                    and sampled < MAX_SAMPLE_COLUMNS
                    and isinstance(ctype, (SAString, SAEnum))
                    and col["name"] not in pk
                    and (getattr(ctype, "length", None) or 0) <= 100
                ):
                    samples = _sample_values(engine, tname, col["name"])
                    sampled += 1
                default = col.get("default")
                columns.append(
                    ColumnInfo(
                        name=col["name"],
                        type=_type_str(engine, ctype),
                        nullable=bool(col.get("nullable", True)),
                        primary_key=col["name"] in pk,
                        default=None if default is None else str(default),
                        comment=col.get("comment"),
                        sample_values=samples,
                    )
                )
            fks: List[ForeignKeyInfo] = []
            for fk in inspector.get_foreign_keys(tname):
                info = ForeignKeyInfo(
                    name=fk.get("name"),
                    columns=list(fk["constrained_columns"]),
                    referred_table=fk["referred_table"],
                    referred_columns=list(fk["referred_columns"]),
                )
                fks.append(info)
                relationships.append(
                    RelationshipInfo(
                        from_table=tname,
                        from_columns=info.columns,
                        to_table=info.referred_table,
                        to_columns=info.referred_columns,
                    )
                )
            indexes = [
                IndexInfo(name=ix.get("name"), columns=[c for c in ix["column_names"] if c], unique=bool(ix.get("unique")))
                for ix in inspector.get_indexes(tname)
            ]
            tables.append(TableInfo(name=tname, columns=columns, primary_key=pk, foreign_keys=fks, indexes=indexes))
    except SQLAlchemyError as exc:
        logger.error("Schema discovery failed: %s", type(exc).__name__)
        raise SchemaDiscoveryError("Could not read the database schema. Check the account's SELECT privileges.") from None

    schema = SchemaInfo(database=database, tables=tables, relationships=relationships)
    schema.fingerprint = schema_fingerprint(schema)
    return schema


def schema_fingerprint(schema: SchemaInfo) -> str:
    """Hash of the structure only (names, types, keys, indexes); sample values are excluded."""
    payload = [
        {
            "t": t.name,
            "c": [(c.name, c.type, c.nullable) for c in t.columns],
            "pk": t.primary_key,
            "fk": [(f.columns, f.referred_table, f.referred_columns) for f in t.foreign_keys],
            "ix": [(i.name, i.columns, i.unique) for i in t.indexes],
        }
        for t in schema.tables
    ]
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:16]


def summarize_tables(schema: SchemaInfo) -> List[TableSummary]:
    return [
        TableSummary(
            name=t.name,
            column_count=len(t.columns),
            primary_key=t.primary_key,
            foreign_key_count=len(t.foreign_keys),
        )
        for t in schema.tables
    ]


# ---- text renderers (these strings are what gets embedded and sent to the LLM) ----
def table_to_text(table: TableInfo, database: str) -> str:
    lines = [f"Table: {table.name} (database: {database})", "Columns:"]
    for c in table.columns:
        flags = []
        if c.primary_key:
            flags.append("PRIMARY KEY")
        if not c.nullable and not c.primary_key:
            flags.append("NOT NULL")
        line = f"- {c.name} {c.type}" + (" " + " ".join(flags) if flags else "")
        if c.comment:
            line += f"  -- {sanitize_untrusted_value(c.comment, 120)}"
        if c.sample_values:
            line += "  -- example values: " + ", ".join(f"'{v}'" for v in c.sample_values)
        lines.append(line)
    if table.primary_key:
        lines.append("Primary key: " + ", ".join(table.primary_key))
    for fk in table.foreign_keys:
        left = ", ".join(f"{table.name}.{c}" for c in fk.columns)
        right = ", ".join(f"{fk.referred_table}.{c}" for c in fk.referred_columns)
        lines.append(f"Foreign key: {left} -> {right}")
    for ix in table.indexes:
        lines.append(f"Index: {ix.name} ({', '.join(ix.columns)})" + (" UNIQUE" if ix.unique else ""))
    return "\n".join(lines)


def compact_table_text(table: TableInfo, database: str, max_samples: int = 5) -> str:
    """Token-efficient schema representation for LLM prompts while preserving keys, types, and sample values."""
    lines = [f"Table: {table.name} (db: {database})"]
    for c in table.columns:
        tag = " PK" if c.primary_key else (" NOT NULL" if not c.nullable else "")
        line = f"  {c.name}: {c.type}{tag}"
        if c.sample_values:
            vals = ", ".join(f"'{v}'" for v in c.sample_values[:max_samples])
            line += f" [e.g. {vals}]"
        lines.append(line)
    for fk in table.foreign_keys:
        left = ",".join(fk.columns)
        right = ",".join(f"{fk.referred_table}.{c}" for c in fk.referred_columns)
        lines.append(f"  FK: {left} -> {right}")
    return "\n".join(lines)


def relationship_to_text(rel: RelationshipInfo, database: str) -> str:
    cond = " AND ".join(
        f"{rel.from_table}.{a} = {rel.to_table}.{b}" for a, b in zip(rel.from_columns, rel.to_columns)
    )
    return (
        f"Relationship in {database}: {rel.describe()}\n"
        f"Table {rel.from_table} references table {rel.to_table}. Join condition: {cond}"
    )
