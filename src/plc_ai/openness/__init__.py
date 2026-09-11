"""Openness bridge integration (Phase 6, optional).

Re-exports from :mod:`plc_ai.openness.bridge_client` so the package can be
imported as ``from plc_ai.openness import OpennessBridgeClient``.
"""

from __future__ import annotations

from plc_ai.openness.bridge_client import (
    OPENNESS_BASE_URL,
    CompilationResult,
    OpennessBridgeClient,
    OpennessError,
)

__all__ = [
    "OPENNESS_BASE_URL",
    "OpennessBridgeClient",
    "OpennessError",
    "CompilationResult",
]
