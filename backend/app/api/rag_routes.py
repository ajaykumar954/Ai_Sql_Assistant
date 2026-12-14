from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Depends, File, UploadFile

from app.core.exceptions import BadRequestError, PayloadTooLargeError
from app.dependencies import Container, get_container
from app.schemas.sql import RagIngestRequest, RagReindexRequest, RagSearchRequest

router = APIRouter(prefix="/api/rag", tags=["rag"])


@router.post("/ingest")
def ingest(req: RagIngestRequest = RagIngestRequest(), c: Container = Depends(get_container)) -> Dict[str, Any]:
    return c.rag_service.ingest(req.include_documents, req.include_schema)


@router.post("/upload", status_code=201)
async def upload(file: UploadFile = File(...), c: Container = Depends(get_container)) -> Dict[str, Any]:
    limit = c.settings.max_upload_bytes
    data = bytearray()
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > limit:
            raise PayloadTooLargeError(f"File exceeds the {c.settings.max_upload_mb} MB limit.")
    if not file.filename:
        raise BadRequestError("A file name is required.")
    return c.rag_service.upload(file.filename, bytes(data))


@router.get("/documents")
def documents(c: Container = Depends(get_container)) -> Dict[str, Any]:
    return c.rag_service.documents()


@router.delete("/documents/{name}")
def delete_document(name: str, c: Container = Depends(get_container)) -> Dict[str, Any]:
    return {"removed_chunks": c.rag_service.delete_document(name)}


@router.post("/reindex")
def reindex(req: RagReindexRequest = RagReindexRequest(), c: Container = Depends(get_container)) -> Dict[str, Any]:
    return c.rag_service.reindex(req.include_documents)


@router.post("/search")
def search(req: RagSearchRequest, c: Container = Depends(get_container)) -> Dict[str, Any]:
    return c.rag_service.search(req.query, req.top_k, req.document_type)
