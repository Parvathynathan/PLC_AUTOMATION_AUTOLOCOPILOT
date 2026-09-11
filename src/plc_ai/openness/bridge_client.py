"""Openness bridge — optional HTTP client for TIA Portal integration.

This module provides a **lightweight HTTP client** that connects to an
external Openness adapter (e.g. a .NET service running on Windows with
TIA Portal) exposed as a REST API. The adapter itself is NOT part of
this Python package — it must be deployed separately on a Windows
machine with TIA Portal and the Openness API.

This is an *optional* component: when ``OPENNESS_BASE_URL`` is not
configured, every function returns a controlled error dict instead of
crashing. This keeps the Python agent usable without TIA Portal.

Architecture::

    Python agent  ──HTTP/JSON──>  Openness adapter (.NET, Windows)
                                       │
                                       └──> TIA Portal Openness API
                                                │
                                                └──> S7-PLCSIM / S7-1500

The adapter pattern is validated by the community (renanlido/tia-openness,
T-IA Connect) and documented in ``docs/TIA_OPENNESS_GUIDE.md``.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
from dataclasses import dataclass
from typing import Any

__all__ = [
    "OpennessBridgeClient",
    "OpennessError",
    "CompilationResult",
    "OPENNESS_BASE_URL",
]

log = logging.getLogger(__name__)

#: Base URL of the Openness adapter. If empty or unset, all calls return
#: ``{"error": "Openness bridge not configured"}`` instead of raising.
OPENNESS_BASE_URL: str = os.getenv("OPENNESS_BASE_URL", "")


class OpennessError(Exception):
    """Raised when the Openness bridge returns an unexpected HTTP error."""


@dataclass(frozen=True, slots=True)
class CompilationResult:
    """Result of an Openness compilation request."""

    ok: bool
    block_name: str
    message: str
    diagnostics: list[dict[str, Any]] | None = None


# --------------------------------------------------------------------------- #
# client
# --------------------------------------------------------------------------- #
class OpennessBridgeClient:
    """HTTP client for the Openness adapter REST API.

    The client is intentionally thin: it serialises requests, sends them
    via ``urllib`` (no third-party HTTP libs), and deserialises the JSON
    response. All errors are captured as dicts, never raised.

    Usage::

        client = OpennessBridgeClient()
        result = client.enviar_scl_para_compilar(scl_text, "FB_MyBlock")
        if result["ok"]:
            print("Compilation succeeded")
    """

    def __init__(self, base_url: str | None = None, timeout_s: float = 30.0) -> None:
        self.base_url = (base_url or OPENNESS_BASE_URL).rstrip("/")
        self.timeout_s = timeout_s

    def _configured(self) -> bool:
        return bool(self.base_url)

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """POST JSON to the adapter and return the parsed response."""
        if not self._configured():
            return {"ok": False, "error": "Openness bridge not configured"}
        url = f"{self.base_url}{path}"
        payload = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            log.warning("Openness bridge request failed: %s", exc)
            return {"ok": False, "error": f"HTTP error: {exc}"}
        except Exception as exc:  # noqa: BLE001
            log.warning("Openness bridge unexpected error: %s", exc)
            return {"ok": False, "error": str(exc)}

    def _get(self, path: str) -> dict[str, Any]:
        """GET from the adapter and return the parsed response."""
        if not self._configured():
            return {"ok": False, "error": "Openness bridge not configured"}
        url = f"{self.base_url}{path}"
        req = urllib.request.Request(url, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.URLError as exc:
            log.warning("Openness bridge request failed: %s", exc)
            return {"ok": False, "error": f"HTTP error: {exc}"}
        except Exception as exc:  # noqa: BLE001
            log.warning("Openness bridge unexpected error: %s", exc)
            return {"ok": False, "error": str(exc)}

    # -- public API -------------------------------------------------------- #

    def enviar_scl_para_compilar(
        self,
        scl: str,
        nombre_bloque: str,
        *,
        proyecto: str = "PLC_AI_Agent",
    ) -> dict[str, Any]:
        """Send SCL source to the Openness adapter for compilation.

        Args:
            scl: the SCL source code to compile.
            nombre_bloque: target block name (e.g. ``"FB_ProteccionTermica"``).
            proyecto: TIA Portal project name (default ``"PLC_AI_Agent"``).

        Returns:
            ``{"ok": True, "block_name": ..., "message": ...}`` on success,
            or ``{"ok": False, "error": ...}`` on failure.
        """
        return self._post(
            "/compile",
            {"scl": scl, "block_name": nombre_bloque, "project": proyecto},
        )

    def estado_compilacion(self, request_id: str) -> dict[str, Any]:
        """Check the status of an asynchronous compilation request.

        Args:
            request_id: the id returned by ``enviar_scl_para_compilar``.

        Returns:
            ``{"ok": True, "status": "pending"|"done"|"error", ...}`` or
            an error dict.
        """
        return self._get(f"/status/{request_id}")

    def listar_bloques(self, proyecto: str = "PLC_AI_Agent") -> dict[str, Any]:
        """List compiled blocks in the TIA Portal project.

        Returns:
            ``{"ok": True, "blocks": [...]}`` or an error dict.
        """
        return self._get(f"/blocks?project={proyecto}")

    def health_check(self) -> dict[str, Any]:
        """Check if the Openness adapter is reachable and healthy.

        Returns:
            ``{"ok": True, "version": ...}`` or an error dict.
        """
        return self._get("/health")
