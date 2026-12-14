"""Loading, extraction and cleaning of TXT/PDF documents plus schema-to-document conversion."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import List

from langchain_core.documents import Document

from app.core.exceptions import BadRequestError
from app.core.security import clean_text
from app.database.schema_loader import relationship_to_text, table_to_text
from app.schemas.database import SchemaInfo

GLOBAL_DB = "global"
TYPE_DOC = "sql_documentation"
TYPE_EXAMPLE = "sql_example"
TYPE_UPLOAD = "uploaded"
TYPE_SCHEMA_TABLE = "schema_table"
TYPE_SCHEMA_REL = "schema_relationship"
SCHEMA_TYPES = [TYPE_SCHEMA_TABLE, TYPE_SCHEMA_REL]
KNOWLEDGE_TYPES = [TYPE_DOC, TYPE_EXAMPLE, TYPE_UPLOAD]
_DB_HEADER = re.compile(r"^\s*#\s*database\s*:\s*([A-Za-z0-9_$-]+)\s*$", re.I | re.M)


def _read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    # Permit occasional embedded NULs in otherwise textual exports; reject files that are
    # overwhelmingly binary before decoding. Uploaded files are separately type and size checked.
    sample = raw[:4096]
    if sample and sample.count(b"\x00") / len(sample) > 0.05:
        raise BadRequestError(f"'{path.name}' does not look like a text file.")
    for enc in ("utf-8-sig", "utf-16", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise BadRequestError(f"'{path.name}' could not be decoded as text.")


def _read_pdf(path: Path) -> str:
    from langchain_community.document_loaders import PyPDFLoader

    try:
        pages = PyPDFLoader(str(path)).load()
    except Exception as exc:  # noqa: BLE001
        raise BadRequestError(f"'{path.name}' could not be read as a PDF ({type(exc).__name__}).") from None
    return "\n\n".join(p.page_content for p in pages)


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def load_file(path: Path, document_type: str, display_name: str | None = None) -> List[Document]:
    """Load one file as a single cleaned Document (splitting happens later)."""
    suffix = path.suffix.lower()
    if suffix == ".txt":
        raw = _read_text_file(path)
    elif suffix == ".pdf":
        raw = _read_pdf(path)
    else:
        raise BadRequestError(f"Unsupported file type '{suffix}'. Only .txt and .pdf are supported.")
    database = GLOBAL_DB
    header = _DB_HEADER.search(raw)
    if header:
        database = header.group(1)
        raw = _DB_HEADER.sub("", raw, count=1)
    text = clean_text(raw)
    if not text:
        raise BadRequestError(f"'{path.name}' contains no extractable text.")
    name = display_name or path.name
    return [
        Document(
            page_content=text,
            metadata={
                "document_name": name,
                "document_type": document_type,
                "table_name": "",
                "database_name": database,
                "source": name,
                "content_hash": content_hash(text),
            },
        )
    ]


def load_directory(directory: Path) -> List[Document]:
    docs: List[Document] = []
    if not directory.exists():
        return docs
    for path in sorted(directory.glob("*.txt")):
        dtype = TYPE_EXAMPLE if "example" in path.stem.lower() else TYPE_DOC
        docs.extend(load_file(path, dtype))
    return docs


def schema_documents(schema: SchemaInfo) -> List[Document]:
    """One document per table plus one per foreign-key relationship."""
    docs: List[Document] = []
    for table in schema.tables:
        docs.append(
            Document(
                page_content=table_to_text(table, schema.database),
                metadata={
                    "document_name": f"{schema.database}.{table.name}",
                    "document_type": TYPE_SCHEMA_TABLE,
                    "table_name": table.name,
                    "database_name": schema.database,
                    "source": f"schema:{schema.database}",
                    "ref_table": "",
                    "chunk_index": 0,
                    "chunk_count": 1,
                },
            )
        )
    for rel in schema.relationships:
        docs.append(
            Document(
                page_content=relationship_to_text(rel, schema.database),
                metadata={
                    "document_name": f"{schema.database}.{rel.from_table}->{rel.to_table}",
                    "document_type": TYPE_SCHEMA_REL,
                    "table_name": rel.from_table,
                    "database_name": schema.database,
                    "source": f"schema:{schema.database}",
                    "ref_table": rel.to_table,
                    "chunk_index": 0,
                    "chunk_count": 1,
                },
            )
        )
    return docs
