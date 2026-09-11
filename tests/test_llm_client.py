"""Tests for the Ollama chat client (mock HTTP, no real Ollama).

Verifies response parsing, retry on transient errors, and connection
failure handling — all without touching the network.
"""

from __future__ import annotations

import io
import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from plc_ai.agent.llm_client import OllamaChatClient


def _make_response(payload: dict[str, Any], code: int = 200) -> MagicMock:
    """Build a mock ``urllib.response.addinfourl``."""
    body = json.dumps(payload).encode("utf-8")
    resp = MagicMock()
    resp.read.return_value = body
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    resp.status = code
    return resp


def _make_error(code: int, reason: str = "error") -> Any:
    """Build a mock ``urllib.error.HTTPError``."""
    import urllib.error

    return urllib.error.HTTPError(
        url="http://localhost:11434/api/chat",
        code=code,
        msg=reason,
        hdrs=None,
        fp=io.BytesIO(b""),
    )


class TestOllamaChatClient:
    def test_parse_tool_call_response(self) -> None:
        """Ollama returns a tool_call — the client must pass it through."""
        ollama_resp = {
            "model": "qwen2.5-coder:7b",
            "message": {
                "role": "assistant",
                "content": "Let me read the motor temperature.",
                "tool_calls": [
                    {
                        "function": {
                            "name": "leer_tags",
                            "arguments": {"tags": ["motor.temp_C"]},
                        }
                    }
                ],
            },
        }
        client = OllamaChatClient(host="localhost:99999", model="test")
        mock_resp = _make_response(ollama_resp)

        with patch("urllib.request.urlopen", return_value=mock_resp):
            result = client.chat(
                system="You are a test.",
                messages=[{"role": "user", "content": "read temp"}],
            )

        assert "message" in result
        tc = result["message"]["tool_calls"][0]["function"]
        assert tc["name"] == "leer_tags"
        assert tc["arguments"]["tags"] == ["motor.temp_C"]

    def test_parse_final_answer_response(self) -> None:
        """Ollama returns a plain text answer (no tool call)."""
        ollama_resp = {
            "model": "qwen2.5-coder:7b",
            "message": {
                "role": "assistant",
                "content": "Motor temperature is 62.5 °C, quality good.",
            },
        }
        client = OllamaChatClient(host="localhost:99999")
        mock_resp = _make_response(ollama_resp)

        with patch("urllib.request.urlopen", return_value=mock_resp):
            result = client.chat(
                system="test",
                messages=[{"role": "user", "content": "what is the temp?"}],
            )

        assert result["message"]["content"] == "Motor temperature is 62.5 °C, quality good."
        assert "tool_calls" not in result["message"]

    def test_retry_on_502(self) -> None:
        """A single 502 triggers one retry; the second call succeeds."""
        ok_resp = {
            "model": "test",
            "message": {"role": "assistant", "content": "OK"},
        }
        error_502 = _make_error(502, "Bad Gateway")
        good = _make_response(ok_resp)

        call_count = 0

        def _side_effect(req: Any, timeout: float = 0) -> Any:  # noqa: ARG001
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise error_502
            return good

        client = OllamaChatClient(host="localhost:99999")
        with patch("urllib.request.urlopen", side_effect=_side_effect):
            result = client.chat(system="test", messages=[])

        assert call_count == 2
        assert result["message"]["content"] == "OK"

    def test_raises_on_persistent_503(self) -> None:
        """Two consecutive 503s → ConnectionError after 1 retry."""
        client = OllamaChatClient(host="localhost:99999")
        error_503 = _make_error(503, "Service Unavailable")

        with (
            patch("urllib.request.urlopen", side_effect=error_503),
            pytest.raises(ConnectionError, match="503"),
        ):
            client.chat(system="test", messages=[])

    def test_raises_on_connection_refused(self) -> None:
        """Network unreachable → ConnectionError with host info."""
        import urllib.error

        client = OllamaChatClient(host="nohost:99999")
        with (
            patch(
                "urllib.request.urlopen",
                side_effect=urllib.error.URLError("Connection refused"),
            ),
            pytest.raises(ConnectionError, match="Cannot reach Ollama"),
        ):
            client.chat(system="test", messages=[])

    def test_empty_response_raises_value_error(self) -> None:
        """An empty body from Ollama → ValueError."""
        resp = MagicMock()
        resp.read.return_value = b""
        resp.__enter__ = MagicMock(return_value=resp)
        resp.__exit__ = MagicMock(return_value=False)

        client = OllamaChatClient(host="localhost:99999")
        with (
            patch("urllib.request.urlopen", return_value=resp),
            pytest.raises(ValueError, match="empty"),
        ):
            client.chat(system="test", messages=[])

    def test_missing_message_key_raises_value_error(self) -> None:
        """Response without 'message' key → ValueError."""
        resp = _make_response({"model": "test", "done": True})
        client = OllamaChatClient(host="localhost:99999")
        with (
            patch("urllib.request.urlopen", return_value=resp),
            pytest.raises(ValueError, match="missing 'message'"),
        ):
            client.chat(system="test", messages=[])

    def test_tools_are_included_in_payload(self) -> None:
        """When tools are passed, they appear in the request body."""
        sent_body: list[bytes] = []

        def _capture(req: Any, timeout: float = 0) -> Any:  # noqa: ARG001
            sent_body.append(req.data)
            return _make_response({"model": "t", "message": {"role": "assistant", "content": "OK"}})

        client = OllamaChatClient(host="localhost:99999")
        tools = [{"type": "function", "function": {"name": "test_fn"}}]
        with patch("urllib.request.urlopen", side_effect=_capture):
            client.chat(system="test", messages=[], tools=tools)

        payload = json.loads(sent_body[0])
        assert payload["tools"] == tools
        assert payload["stream"] is False
