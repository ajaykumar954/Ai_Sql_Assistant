"""Ollama client with tuned generation parameters, streaming, configurable timeouts, and cancellation."""
from __future__ import annotations

import json
import logging
import threading
from typing import Callable, Dict, List, Optional, Tuple

import httpx
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_ollama import ChatOllama

from app.config import Settings
from app.core.exceptions import LLMUnavailableError

logger = logging.getLogger(__name__)


class RequestCancelledError(Exception):
    """Raised when an active LLM request is cancelled by the caller."""


class OllamaClient:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._model = settings.ollama_model
        self._cache: Dict[Tuple[str, bool, int, int], ChatOllama] = {}
        self._lock = threading.Lock()

    # ---- configuration ----
    @property
    def model(self) -> str:
        return self._model

    @property
    def base_url(self) -> str:
        return self._settings.ollama_base_url

    def set_model(self, model: str) -> None:
        with self._lock:
            self._model = model

    def _chat(self, json_mode: bool, timeout_seconds: Optional[int] = None) -> ChatOllama:
        timeout = timeout_seconds or self._settings.ollama_timeout_seconds
        key = (self._model, json_mode, timeout, self._settings.ollama_num_ctx)
        with self._lock:
            if key not in self._cache:
                self._cache[key] = ChatOllama(
                    model=self._model,
                    base_url=self._settings.ollama_base_url,
                    temperature=self._settings.llm_temperature,
                    num_ctx=self._settings.ollama_num_ctx,
                    num_predict=self._settings.ollama_num_predict,
                    keep_alive=self._settings.ollama_keep_alive,
                    format="json" if json_mode else None,
                    client_kwargs={"timeout": timeout},
                )
            return self._cache[key]

    # ---- health ----
    def list_models(self, timeout: float = 3.0) -> List[str]:
        """Models installed in the local Ollama. Raises LLMUnavailableError if unreachable."""
        try:
            resp = httpx.get(f"{self._settings.ollama_base_url.rstrip('/')}/api/tags", timeout=timeout)
            resp.raise_for_status()
            return sorted(m.get("name", "") for m in resp.json().get("models", []) if m.get("name"))
        except (httpx.HTTPError, ValueError) as exc:
            raise LLMUnavailableError(self._unreachable_message()) from exc

    def status(self) -> Dict[str, object]:
        try:
            installed = self.list_models(timeout=2.0)
        except LLMUnavailableError as exc:
            return {"available": False, "model": self._model, "model_installed": False, "installed": [], "message": exc.message}
        wanted = {self._model, f"{self._model}:latest"}
        found = any(m in wanted for m in installed)
        return {
            "available": True,
            "model": self._model,
            "model_installed": found,
            "installed": installed,
            "message": "ok" if found else f"Model '{self._model}' is not installed. Run: ollama pull {self._model}",
        }

    def _unreachable_message(self) -> str:
        return (
            f"Cannot reach Ollama at {self._settings.ollama_base_url}. Install Ollama, start it (ollama serve) "
            f"and pull the model (ollama pull {self._model})."
        )

    # ---- generation ----
    def generate(
        self,
        system: str,
        user: str,
        json_mode: bool = False,
        timeout_seconds: Optional[int] = None,
    ) -> str:
        messages = [SystemMessage(content=system), HumanMessage(content=user)]
        try:
            reply = self._chat(json_mode, timeout_seconds=timeout_seconds).invoke(messages)
        except Exception as exc:  # noqa: BLE001 - mapped to actionable messages
            raise LLMUnavailableError(self._map_error(exc, timeout_seconds)) from None
        content = reply.content
        if isinstance(content, list):
            content = "".join(part if isinstance(part, str) else str(part.get("text", "")) for part in content)
        return str(content).strip()

    def stream_generate(
        self,
        system: str,
        user: str,
        json_mode: bool = False,
        *,
        on_token: Optional[Callable[[str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        timeout_seconds: Optional[int] = None,
    ) -> str:
        """Stream response from Ollama /api/chat with real cancellation support."""
        if cancel_event is not None and cancel_event.is_set():
            raise RequestCancelledError("Request cancelled.")
        timeout = timeout_seconds or self._settings.ollama_timeout_seconds
        url = f"{self._settings.ollama_base_url.rstrip('/')}/api/chat"
        payload: Dict[str, object] = {
            "model": self._model,
            "stream": True,
            "keep_alive": self._settings.ollama_keep_alive,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "options": {
                "temperature": self._settings.llm_temperature,
                "num_ctx": self._settings.ollama_num_ctx,
                "num_predict": self._settings.ollama_num_predict,
            },
        }
        if json_mode:
            payload["format"] = "json"

        parts: List[str] = []
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout, connect=min(10.0, float(timeout)))) as client:
                with client.stream("POST", url, json=payload) as resp:
                    resp.raise_for_status()
                    for line in resp.iter_lines():
                        if cancel_event is not None and cancel_event.is_set():
                            raise RequestCancelledError("Request cancelled.")
                        if not line:
                            continue
                        chunk = json.loads(line)
                        if chunk.get("error"):
                            raise LLMUnavailableError(str(chunk["error"]))
                        delta = (chunk.get("message") or {}).get("content", "")
                        if delta:
                            parts.append(delta)
                            if on_token is not None:
                                on_token(delta)
                        if chunk.get("done"):
                            break
        except RequestCancelledError:
            raise
        except LLMUnavailableError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise LLMUnavailableError(self._map_error(exc, timeout)) from None
        return "".join(parts).strip()

    def _map_error(self, exc: Exception, timeout_seconds: Optional[int] = None) -> str:
        name = type(exc).__name__
        text = str(exc).lower()
        timeout = timeout_seconds or self._settings.ollama_timeout_seconds
        if isinstance(exc, (httpx.ConnectError, ConnectionError)) or ("connect" in text and "refused" in text):
            return self._unreachable_message()
        if "not found" in text or (name in {"ResponseError", "HTTPStatusError"} and "404" in text):
            return f"Model '{self._model}' is not installed in Ollama. Run: ollama pull {self._model}"
        if isinstance(exc, (httpx.TimeoutException, TimeoutError)) or "timed out" in text:
            return (
                f"Ollama timed out after {timeout}s. Try a smaller model "
                "(e.g. qwen2.5-coder:3b or llama3.2:3b) or increase OLLAMA_TIMEOUT_SECONDS."
            )
        logger.warning("Ollama call failed: %s", name)
        return f"The language model call failed ({name}). Check that Ollama is running and the model is installed."
