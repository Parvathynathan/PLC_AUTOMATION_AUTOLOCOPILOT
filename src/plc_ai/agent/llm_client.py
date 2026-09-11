"""Minimal Ollama chat client over stdlib urllib (zero extra dependencies).

Talks to the ``/api/chat`` endpoint with function-calling support (tools).
Designed for the local LLM agent; no streaming, no async, no retries beyond
the single 502/503 recovery specified in Phase 3.

Env vars (override via constructor arguments):

- ``OLLAMA_HOST``    — ``host:port`` (default ``localhost:11434``; inside the
  Docker network use ``ollama:11434``)
- ``OLLAMA_MODEL``   — model name (default ``qwen2.5-coder:7b``)
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any

__all__ = ["OllamaChatClient"]

log = logging.getLogger(__name__)

_DEFAULT_HOST = "localhost:11434"
_DEFAULT_MODEL = "qwen2.5-coder:7b"
_CONNECT_TIMEOUT = 5.0
_READ_TIMEOUT = 90.0
_MAX_RETRIES = 1  # retry once on transient 502/503


class OllamaChatClient:
    """Blocking chat client for the Ollama ``/api/chat`` endpoint."""

    def __init__(
        self,
        *,
        host: str | None = None,
        model: str | None = None,
        connect_timeout: float = _CONNECT_TIMEOUT,
        read_timeout: float = _READ_TIMEOUT,
    ) -> None:
        self.host = host or os.getenv("OLLAMA_HOST", _DEFAULT_HOST)
        self.model = model or os.getenv("OLLAMA_MODEL", _DEFAULT_MODEL)
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout

    # -- public API --------------------------------------------------------- #

    def chat(
        self,
        *,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        """Send a chat completion request and return the parsed response.

        Args:
            system: system prompt prepended to every request.
            messages: conversation history (``role`` + ``content`` dicts).
            tools: tool schemas in OpenAI function-calling format (optional).
            temperature: sampling temperature (low for deterministic output).

        Returns:
            The full Ollama JSON response as a dict.

        Raises:
            ConnectionError: on network failure or non-retryable HTTP error.
            ValueError: if the response is empty or malformed.
        """
        url = f"http://{self.host}/api/chat"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "stream": False,
            "options": {"temperature": temperature},
        }
        if tools:
            payload["tools"] = tools

        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        raw = self._do_request(req)
        if not raw:
            raise ValueError("Ollama returned an empty response")
        result = json.loads(raw)
        if "message" not in result:
            raise ValueError(f"Ollama response missing 'message' key: {list(result)}")
        return result

    # -- internals ---------------------------------------------------------- #

    def _do_request(self, req: urllib.request.Request) -> str:
        """Execute the HTTP request with a single retry on 502/503."""
        last_exc: Exception | None = None
        for attempt in range(_MAX_RETRIES + 1):
            try:
                timeout = self.connect_timeout + self.read_timeout
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return resp.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if exc.code in (502, 503) and attempt < _MAX_RETRIES:
                    log.warning("Ollama %s on attempt %d — retrying", exc.code, attempt + 1)
                    continue
                raise ConnectionError(f"Ollama HTTP {exc.code}: {exc.reason}") from exc
            except urllib.error.URLError as exc:
                raise ConnectionError(f"Cannot reach Ollama at {self.host}: {exc.reason}") from exc

        raise ConnectionError(f"Ollama request failed after {_MAX_RETRIES} retries: {last_exc}")
