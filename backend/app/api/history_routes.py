from __future__ import annotations

from typing import Dict, Optional

from fastapi import APIRouter, Depends, Query

from app.core.exceptions import NotFoundError
from app.dependencies import Container, get_container
from app.schemas.sql import HistoryItem, HistoryList

router = APIRouter(prefix="/api/history", tags=["history"])


@router.get("", response_model=HistoryList)
def list_history(
    q: Optional[str] = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    c: Container = Depends(get_container),
):
    items, total = c.history.list_queries(q, limit, offset)
    return HistoryList(items=[HistoryItem(**i) for i in items], total=total)


@router.get("/{history_id}", response_model=HistoryItem)
def get_history(history_id: int, c: Container = Depends(get_container)):
    item = c.history.get_query(history_id)
    if item is None:
        raise NotFoundError(f"History entry {history_id} was not found.")
    return HistoryItem(**item)


@router.delete("/{history_id}")
def delete_history(history_id: int, c: Container = Depends(get_container)) -> Dict[str, bool]:
    if not c.history.delete_query(history_id):
        raise NotFoundError(f"History entry {history_id} was not found.")
    return {"deleted": True}


@router.delete("")
def clear_history(c: Container = Depends(get_container)) -> Dict[str, int]:
    return {"deleted": c.history.clear_queries()}
