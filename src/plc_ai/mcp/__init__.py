"""Model Context Protocol server (Phase 2).

Exposes the seven PLC tools (``leer_tags``, ``leer_estado``, ``leer_alarmas``,
``historial_sensores``, ``crear_orden_trabajo``, ``generar_scl``,
``validar_scl``) to an LLM agent over MCP. Built on the official
``mcp`` SDK (modelcontextprotocol/python-sdk ≥ 2.0, class ``MCPServer``).
"""

from __future__ import annotations

from plc_ai.mcp.server import (
    ALARM_THRESHOLDS,
    CONFIG_ENV_VARS,
    AlarmRule,
    PlcMcpServer,
    detect_alarms,
    main,
)

__all__ = [
    "ALARM_THRESHOLDS",
    "CONFIG_ENV_VARS",
    "AlarmRule",
    "PlcMcpServer",
    "detect_alarms",
    "main",
]
