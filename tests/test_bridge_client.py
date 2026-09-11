"""Tests for the Openness bridge client (Phase 6).

Because the real adapter requires TIA Portal on Windows, these tests mock
the HTTP layer entirely — no .NET, no TIA, no real network. They lock:

1. the ``OPENNESS_BASE_URL`` contract (empty -> controlled error),
2. the request/response payload shapes,
3. graceful handling of HTTP failures.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

from plc_ai.openness.bridge_client import OPENNESS_BASE_URL, OpennessBridgeClient


class _FakeHTTPResponse:
    def __init__(self, payload: str) -> None:
        self._payload = payload.encode("utf-8")

    def __enter__(self) -> _FakeHTTPResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._payload


class TestNotConfigured:
    def test_enviar_scl_returns_controlled_error(self) -> None:
        """Without OPENNESS_BASE_URL the client must not crash."""
        client = OpennessBridgeClient(base_url=None)
        result = client.enviar_scl_para_compilar("scl...", "FB_Test")
        assert result == {"ok": False, "error": "Openness bridge not configured"}

    def test_estado_compilacion_returns_controlled_error(self) -> None:
        client = OpennessBridgeClient(base_url=None)
        result = client.estado_compilacion("req-1")
        assert result == {"ok": False, "error": "Openness bridge not configured"}

    def test_health_check_returns_controlled_error(self) -> None:
        client = OpennessBridgeClient(base_url=None)
        result = client.health_check()
        assert result == {"ok": False, "error": "Openness bridge not configured"}

    def test_module_default_reads_env(self) -> None:
        """The module-level value comes from the environment (default empty)."""
        assert isinstance(OPENNESS_BASE_URL, str)


class TestMockedHTTP:
    def test_enviar_scl_payload_shape(self) -> None:
        client = OpennessBridgeClient(base_url="http://adapter:8800")

        def fake_urlopen(req: Any, timeout: float = 30.0) -> _FakeHTTPResponse:
            body = req.data.decode("utf-8")
            assert req.get_method() == "POST"
            assert req.get_full_url() == "http://adapter:8800/compile"
            assert "FB_ProteccionTermica" in body
            assert '"scl"' in body
            return _FakeHTTPResponse(
                '{"ok": true, "block_name": "FB_ProteccionTermica", "message": "compiled"}'
            )

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = client.enviar_scl_para_compilar(
                "FUNCTION_BLOCK FB_ProteccionTermica ...",
                "FB_ProteccionTermica",
            )
        assert result["ok"] is True
        assert result["block_name"] == "FB_ProteccionTermica"

    def test_estado_compilacion_done(self) -> None:
        client = OpennessBridgeClient(base_url="http://adapter:8800")

        def fake_urlopen(req: Any, timeout: float = 30.0) -> _FakeHTTPResponse:
            assert req.get_method() == "GET"
            assert req.get_full_url() == "http://adapter:8800/status/req-42"
            return _FakeHTTPResponse('{"ok": true, "status": "done", "message": "ok"}')

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = client.estado_compilacion("req-42")
        assert result["ok"] is True
        assert result["status"] == "done"

    def test_http_error_is_captured_not_raised(self) -> None:
        import urllib.error

        client = OpennessBridgeClient(base_url="http://adapter:8800")

        def fake_urlopen(req: Any, timeout: float = 30.0) -> _FakeHTTPResponse:
            raise urllib.error.URLError("connection refused")

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = client.enviar_scl_para_compilar("scl", "FB_X")
        assert result["ok"] is False
        assert "HTTP error" in result["error"]

    def test_malformed_json_is_captured(self) -> None:
        """Non-JSON response -> controlled error, never a crash."""
        client = OpennessBridgeClient(base_url="http://adapter:8800")

        def fake_urlopen(req: Any, timeout: float = 30.0) -> _FakeHTTPResponse:
            return _FakeHTTPResponse("this is not json")

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = client.health_check()
        assert result["ok"] is False
        assert "error" in result

    def test_listar_bloques(self) -> None:
        client = OpennessBridgeClient(base_url="http://adapter:8800")

        def fake_urlopen(req: Any, timeout: float = 30.0) -> _FakeHTTPResponse:
            assert req.get_full_url() == "http://adapter:8800/blocks?project=PLC_AI_Agent"
            return _FakeHTTPResponse('{"ok": true, "blocks": ["FB_Motor"]}')

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            result = client.listar_bloques()
        assert result["ok"] is True
        assert result["blocks"] == ["FB_Motor"]
