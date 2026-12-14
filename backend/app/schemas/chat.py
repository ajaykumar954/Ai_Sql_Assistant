from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field

from app.schemas.sql import ExecuteResponse, GenerateResponse


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=8, max_length=64)
    message: str = Field(min_length=1, max_length=2000)
    execute: bool = False
    top_k: Optional[int] = Field(default=None, ge=1, le=20)
    role: Optional[str] = None
    request_id: Optional[str] = Field(default=None, max_length=64)


class ChatResponse(GenerateResponse):
    session_id: str
    message_id: Optional[int] = None
    result: Optional[ExecuteResponse] = None
    execution_error: Optional[str] = None


class ChatMessageOut(BaseModel):
    id: int
    role: str
    content: str
    sql_text: Optional[str] = None
    history_id: Optional[int] = None
    created_at: str


class ChatHistoryResponse(BaseModel):
    session_id: str
    messages: List[ChatMessageOut]
