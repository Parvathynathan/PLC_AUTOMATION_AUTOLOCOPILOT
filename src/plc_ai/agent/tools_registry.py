"""Build :class:`ToolSpec` list from a started :class:`PlcMcpServer`.

The agent does **not** depend on the MCP protocol — it receives plain
callables via :class:`plc_ai.agent.agent.ToolSpec`.  The handlers in this
module are **coroutine functions** that ``await server.call_tool(...)``
directly, so they run on the agent's event loop (the async ``ReActAgent``
awaits them) without nesting event loops.

Usage::

    server = PlcMcpServer(...)
    await server.start()
    tools = build_tools(server)
    agent = ReActAgent(tools=tools, reasoner=...)
    run = await agent.run("lee la temperatura del motor")
    await server.stop()
"""

from __future__ import annotations

import json
import logging
from typing import Any

from plc_ai.agent.agent import ToolSpec

log = logging.getLogger(__name__)

__all__ = ["build_tools"]

# --------------------------------------------------------------------------- #
# JSON schemas for the 7 tools (matches the MCP contract exactly)
# --------------------------------------------------------------------------- #
_TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    "leer_tags": {
        "type": "object",
        "properties": {
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Tag names to read (e.g. motor.temp_C)",
            },
        },
        "required": ["tags"],
    },
    "leer_estado": {
        "type": "object",
        "properties": {},
    },
    "leer_alarmas": {
        "type": "object",
        "properties": {
            "active_only": {
                "type": "boolean",
                "description": "Only return currently active alarms",
                "default": True,
            },
        },
    },
    "historial_sensores": {
        "type": "object",
        "properties": {
            "tags": {"type": "array", "items": {"type": "string"}},
            "start": {"type": "string", "description": "ISO-8601 start time"},
            "end": {"type": "string", "description": "ISO-8601 end time"},
            "agg": {
                "type": "string",
                "enum": ["raw", "avg", "min", "max"],
                "default": "raw",
            },
        },
        "required": ["tags"],
    },
    "crear_orden_trabajo": {
        "type": "object",
        "properties": {
            "maquina": {"type": "string"},
            "prioridad": {"type": "string", "enum": ["baja", "media", "alta", "critica"]},
            "descripcion": {"type": "string"},
            "accion": {"type": "string"},
        },
        "required": ["maquina", "prioridad", "descripcion", "accion"],
    },
    "generar_scl": {
        "type": "object",
        "properties": {
            "objetivo": {"type": "string", "description": "What the SCL block must do"},
            "contexto": {"type": "string", "description": "Additional context (JSON or free text)"},
            "plantilla": {
                "type": "string",
                "description": "Template name",
                "default": "proteccion_termica",
            },
        },
        "required": ["objetivo"],
    },
    "validar_scl": {
        "type": "object",
        "properties": {
            "scl": {"type": "string", "description": "SCL source code to validate"},
        },
        "required": ["scl"],
    },
}


# --------------------------------------------------------------------------- #
# ToolSpec builder
# --------------------------------------------------------------------------- #


def build_tools(server: Any) -> list[ToolSpec]:
    """Create async :class:`ToolSpec` handlers from a started server.

    Each handler **awaits** ``server.call_tool`` on the caller's event loop —
    no ``asyncio.run`` / ``run_until_complete`` nesting, which would crash
    with "cannot be called from a running event loop" when the ReAct agent
    itself runs inside ``asyncio.run(main())``.

    Args:
        server: a :class:`PlcMcpServer` that has been started (``await
            server.start()`` or used as ``async with``).

    Returns:
        A list of 7 :class:`ToolSpec` objects (one per MCP tool) with async
        handlers.
    """

    def _make_handler(tool_name: str) -> Any:
        async def handler(arguments: dict[str, Any]) -> Any:
            result = await server.call_tool(tool_name, arguments)
            # Extract JSON from the MCP SDK result object.
            if hasattr(result, "content") and result.content:
                text = result.content[0].text
                try:
                    return json.loads(text)
                except (json.JSONDecodeError, TypeError):
                    return text
            return result

        return handler

    return [
        ToolSpec(
            name=name,
            description=_tool_descriptions.get(name, f"Call {name}"),
            handler=_make_handler(name),
        )
        for name in _TOOL_SCHEMAS
    ]


_tool_descriptions: dict[str, str] = {
    "leer_tags": "Read current values of PLC tags (value, unit, timestamp, quality).",
    "leer_estado": "PLC connection health: endpoint, mode, scan time, uptime.",
    "leer_alarmas": "Active alarm list from threshold evaluation on current readings.",
    "historial_sensores": "Historical tag series from local CSV store, with optional aggregation.",
    "crear_orden_trabajo": "Create a CMMS work order (JSON file); never writes to the PLC.",
    "generar_scl": "Generate an IEC 61131-3 SCL FUNCTION_BLOCK from a named template. "
    "Available templates with their parameter keys — use the exact key: "
    "proteccion_termica (limite, histeresis), "
    "supervision_presion (presion_alta, presion_baja), "
    "supervision_velocidad (velocidad_alta, velocidad_baja), "
    "supervision_corriente (corriente_max, corriente_retorno), "
    "supervision_vibracion (vibracion_max, vibracion_histeresis), "
    "control_nivel_tanque (nivel_alto, nivel_bajo, nivel_medio), "
    "control_arranque_parada (no numeric params), "
    "acumulador_horas (no numeric params). "
    "Template names are resolved tolerant to typos and language variants "
    "(e.g. 'proteccion_thermica' resolves to 'proteccion_termica').",
    "validar_scl": "Structurally validate SCL source code (balanced blocks, assignments).",
}


def ollama_tools_schema() -> list[dict[str, Any]]:
    """Return the 7 tool schemas in OpenAI/Ollama function-calling format."""
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": _tool_descriptions.get(name, ""),
                "parameters": schema,
            },
        }
        for name, schema in _TOOL_SCHEMAS.items()
    ]
