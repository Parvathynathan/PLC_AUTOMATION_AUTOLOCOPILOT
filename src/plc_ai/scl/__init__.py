"""SCL (IEC 61131-3) generation and validation (Phase 2 skeleton).

Phase 4 grows this package into a robust SCL toolchain (full parser + LLM
code review); today it ships the template-based generator and the structural
validator consumed by the ``generar_scl`` / ``validar_scl`` MCP tools.
"""

from __future__ import annotations

from plc_ai.scl.generator import TEMPLATES, SclTemplate, generate_scl
from plc_ai.scl.validator import KNOWN_KEYWORDS, SclReport, validate_scl

__all__ = [
    "KNOWN_KEYWORDS",
    "SclReport",
    "SclTemplate",
    "TEMPLATES",
    "generate_scl",
    "validate_scl",
]
