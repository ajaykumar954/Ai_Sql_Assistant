"""Structure-aware document splitting and chunk deduplication."""
from __future__ import annotations

import hashlib
import re
from typing import List, Set

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.config import Settings

_QA_BLOCK_RE = re.compile(r"(?=^Question:\s)", re.M)


def build_splitter(settings: Settings) -> RecursiveCharacterTextSplitter:
    overlap = min(settings.chunk_overlap, max(0, settings.chunk_size // 2))
    return RecursiveCharacterTextSplitter(
        chunk_size=settings.chunk_size,
        chunk_overlap=overlap,
        separators=["\n\n", "\n", ". ", " ", ""],
    )


def _split_structured(text: str, doc_type: str, splitter: RecursiveCharacterTextSplitter, max_size: int) -> List[str]:
    """Keep Question/SQL pairs intact when possible; otherwise split along clean paragraph/sentence boundaries."""
    if doc_type == "sql_example" or "\nQuestion:" in text or text.lstrip().startswith("Question:"):
        blocks = [b.strip() for b in _QA_BLOCK_RE.split(text) if b.strip()]
        if len(blocks) > 1:
            unique_blocks: List[str] = []
            seen_blocks: Set[str] = set()
            for block in blocks:
                bh = hashlib.sha256(re.sub(r"\s+", " ", block).strip().encode("utf-8")).hexdigest()[:24]
                if bh not in seen_blocks:
                    seen_blocks.add(bh)
                    unique_blocks.append(block)
            chunks: List[str] = []
            buf: List[str] = []
            buf_len = 0
            for block in unique_blocks:
                if len(block) > max_size:
                    if buf:
                        chunks.append("\n\n".join(buf))
                        buf, buf_len = [], 0
                    chunks.extend(p.strip() for p in splitter.split_text(block) if p.strip())
                    continue
                extra = len(block) + (2 if buf else 0)
                if buf and buf_len + extra > max_size:
                    chunks.append("\n\n".join(buf))
                    buf, buf_len = [block], len(block)
                else:
                    buf.append(block)
                    buf_len += extra
            if buf:
                chunks.append("\n\n".join(buf))
            return chunks
    return [p.strip() for p in splitter.split_text(text) if p.strip()]


def split_documents(docs: List[Document], settings: Settings) -> List[Document]:
    """Split, deduplicate identical chunks within a batch, and number chunks per source document."""
    splitter = build_splitter(settings)
    out: List[Document] = []
    seen_hashes: Set[str] = set()
    for doc in docs:
        doc_type = str(doc.metadata.get("document_type", ""))
        pieces = _split_structured(doc.page_content, doc_type, splitter, settings.chunk_size)
        unique_pieces: List[str] = []
        for piece in pieces:
            norm = re.sub(r"\s+", " ", piece).strip()
            h = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:24]
            if h in seen_hashes:
                continue
            seen_hashes.add(h)
            unique_pieces.append(piece)
        for i, piece in enumerate(unique_pieces):
            meta = dict(doc.metadata)
            meta["chunk_index"] = i
            meta["chunk_count"] = len(unique_pieces)
            meta["chunk_hash"] = hashlib.sha256(piece.encode("utf-8")).hexdigest()[:16]
            out.append(Document(page_content=piece, metadata=meta))
    return out
