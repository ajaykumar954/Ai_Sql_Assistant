from __future__ import annotations

import asyncio
import json
import threading
from typing import Any, Dict

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.core.exceptions import AppError
from app.dependencies import Container, get_container
from app.llm.ollama_client import RequestCancelledError
from app.schemas.chat import ChatHistoryResponse, ChatRequest, ChatResponse

router = APIRouter(prefix="/api/chat", tags=["chat"])


@router.post("", response_model=ChatResponse)
def chat(req: ChatRequest, c: Container = Depends(get_container)):
    return c.chat_service.chat(req)


@router.post("/stream")
async def chat_stream(req: ChatRequest, request: Request, c: Container = Depends(get_container)):
    """Server-Sent Events endpoint emitting live pipeline stage, token, and result events with real cancellation."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[Dict[str, Any] | None] = asyncio.Queue()
    cancel_event = threading.Event()

    def push(event: str, payload: Dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, {"event": event, **payload})

    def worker() -> None:
        try:
            resp = c.chat_service.chat(req, on_progress=push, cancel_event=cancel_event)
            push("result", {"data": resp.model_dump(mode="json")})
        except RequestCancelledError:
            push("cancelled", {"message": "Request cancelled."})
        except AppError as exc:
            push("error", {"error": {"code": exc.code, "message": exc.message, "details": exc.details}})
        except Exception as exc:  # noqa: BLE001
            push("error", {"error": {"code": "internal_error", "message": f"Unexpected error ({type(exc).__name__})."}})
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    threading.Thread(target=worker, daemon=True).start()

    async def event_generator():
        while True:
            if await request.is_disconnected():
                cancel_event.set()
                break
            try:
                item = await asyncio.wait_for(queue.get(), timeout=0.4)
            except asyncio.TimeoutError:
                continue
            if item is None:
                break
            yield f"data: {json.dumps(item, default=str)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/cancel/{request_id}")
def cancel_chat(request_id: str, c: Container = Depends(get_container)) -> Dict[str, bool]:
    return {"cancelled": c.chat_service.cancel_request(request_id)}


@router.get("/{session_id}", response_model=ChatHistoryResponse)
def get_conversation(session_id: str, c: Container = Depends(get_container)):
    return c.chat_service.messages(session_id)


@router.delete("/{session_id}")
def reset_conversation(session_id: str, c: Container = Depends(get_container)) -> Dict[str, int]:
    return {"deleted_messages": c.chat_service.reset(session_id)}
