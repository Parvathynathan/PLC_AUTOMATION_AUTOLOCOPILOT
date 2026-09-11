"""MCP server exposing the seven PLC tools to an LLM agent (Phase 2).

Contract (SPC of the project — do not change field names or shapes):

============= ================== ============================================
tool          input              output
============= ================== ============================================
leer_tags     {tags: [str]}      {tags: [{name, value, unit, timestamp, quality}]}
leer_estado   {}                 {plc, mode, last_scan_ms, uptime_s}
leer_alarmas  {active_only: bool}{alarms: [{id, tag, level, text, since}]}
historial_sensores {tags, start, {series: [{tag, points: [{t, v}]}]}
                 end, agg}
crear_orden_trabajo {maquina,     {id_ot, estado: "abierta"}
                 prioridad,
                 descripcion,
                 accion}
generar_scl   {objetivo, contexto,{scl, advertencias}
               plantilla}
validar_scl   {scl}               {valido, errores, warnings}
============= ================== ============================================

Configuration comes exclusively from environment variables (never hardcoded):

- ``PLC_ENDPOINT``      OPC UA endpoint (default ``opc.tcp://127.0.0.1:4840``)
- ``PLC_USE_SIMULATOR`` ``true``/``false`` - start the bundled simulator
- ``PLC_NAMESPACE``     OPC UA namespace index (default 2)
- ``HIST_DATA_DIR``     directory with ``tag,t,v`` history CSVs
- ``OT_DIR``            directory for persisted work orders

The SDK package is ``mcp`` (modelcontextprotocol/python-sdk ≥ 2.0). Note the
2.x naming: the class is :class:`MCPServer` (``FastMCP`` was renamed in 2.0).

Run the server over stdio (default MCP transport)::

    PYTHONPATH=src python3 -m plc_ai.mcp.server
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver import MCPServer

from plc_ai.cmms import create_work_order
from plc_ai.history import load_series
from plc_ai.opcua_client import DEFAULT_ENDPOINT, DEFAULT_NS, OpcUaClient, TagReading
from plc_ai.opcua_simulator import (
    DEFAULT_SPECS,
    BackgroundSimulator,
    PlcSimulator,
)
from plc_ai.scl import generate_scl, validate_scl

__all__ = [
    "ALARM_THRESHOLDS",
    "CONFIG_ENV_VARS",
    "AlarmRule",
    "PlcMcpServer",
    "detect_alarms",
    "main",
]

CONFIG_ENV_VARS: tuple[str, ...] = (
    "PLC_ENDPOINT",
    "PLC_USE_SIMULATOR",
    "PLC_NAMESPACE",
    "HIST_DATA_DIR",
    "OT_DIR",
)
"""Environment variables the server reads (see module docstring)."""

log = logging.getLogger(__name__)

_DEFAULT_HIST_DIR = "./data/historical"
_DEFAULT_OT_DIR = "./data/work_orders"

_MONITORED_TAGS: tuple[str, ...] = tuple(
    f"{machine.name}.{tag.name}" for machine in DEFAULT_SPECS for tag in machine.tags
)
"""Tag table used by ``leer_alarmas`` when talking to a real PLC (which cannot
be browsed; the simulator publishes the same names from ``tag_names()``)."""


# --------------------------------------------------------------------------- #
# Alarm thresholds (documented policy)
# --------------------------------------------------------------------------- #
#: One rule per monitored tag. ``op`` is a strict comparison against the
#: simulated ranges of Phase 1 (see opcua_simulator TagSpec bounds).
@dataclass(frozen=True, slots=True)
class AlarmRule:
    """A documented, typed alarm threshold."""

    tag: str
    level: Literal["ALTA", "MEDIA", "BAJA"]
    op: Literal[">", "<"]
    threshold: float
    text: str


ALARM_THRESHOLDS: tuple[AlarmRule, ...] = (
    AlarmRule("motor.temp_C", "ALTA", ">", 80.0, "Motor temperature above 80 °C"),
    AlarmRule("motor.vibracion_Hz", "ALTA", ">", 7.0, "Motor vibration above 7 Hz"),
    AlarmRule("motor.corriente_A", "MEDIA", ">", 30.0, "Motor current above 30 A"),
    AlarmRule("motor.rpm", "MEDIA", "<", 1200.0, "Motor speed below 1200 rpm"),
    AlarmRule("bomba.temp_C", "ALTA", ">", 70.0, "Pump temperature above 70 °C"),
    AlarmRule("bomba.presion_bar", "ALTA", "<", 3.0, "Pump pressure below 3.0 bar"),
    AlarmRule("bomba.caudal_m3h", "MEDIA", "<", 60.0, "Pump flow below 60 m3/h"),
    AlarmRule("cinta.tension_N", "ALTA", ">", 1500.0, "Conveyor tension above 1500 N"),
    AlarmRule("cinta.velocidad_mps", "MEDIA", "<", 1.0, "Conveyor speed below 1.0 m/s"),
)


def detect_alarms(readings: Sequence[TagReading]) -> list[dict[str, str]]:
    """Evaluate the threshold policy against a batch of readings.

    Only ``quality == 1`` (good) readings are evaluated — a bad/uncertain
    value is never allowed to raise a false alarm.

    Returns:
        Tripped rules as ``{"tag", "level", "text"}`` drafts (no id/timing;
        the server attaches those when latching).
    """
    tripped: list[dict[str, str]] = []
    for reading in readings:
        if reading.quality != 1 or not isinstance(reading.value, (int, float)):
            continue
        for rule in ALARM_THRESHOLDS:
            if rule.tag != reading.name:
                continue
            exceeded = (
                reading.value > rule.threshold if rule.op == ">" else reading.value < rule.threshold
            )
            if exceeded:
                tripped.append({"tag": rule.tag, "level": rule.level, "text": rule.text})
    return tripped


def _env_bool(name: str, explicit: bool | None, default: bool) -> bool:
    if explicit is not None:
        return explicit
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


class PlcMcpServer:
    """MCP server bundle: MCPServer + the 7 tools + PLC session lifecycle.

    The wrapper exists so tests (and callers) can use it as an async context
    manager and call tools *in-process* via :meth:`call_tool` — no separate
    MCP client process required. The stdio transport is available through
    ``self.mcp.run_stdio_async()`` for real deployments (:func:`main`).
    """

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        use_simulator: bool | None = None,
        ns: int | None = None,
        hist_dir: str | Path | None = None,
        ot_dir: str | Path | None = None,
        connect_timeout_s: float = 2.0,
        read_timeout_s: float = 1.0,
    ) -> None:
        # Config precedence: explicit argument > env var > default.
        self.endpoint = endpoint or os.getenv("PLC_ENDPOINT", DEFAULT_ENDPOINT)
        self.use_simulator = _env_bool("PLC_USE_SIMULATOR", use_simulator, default=True)
        self.ns = ns if ns is not None else int(os.getenv("PLC_NAMESPACE", str(DEFAULT_NS)))
        self.hist_dir = Path(hist_dir or os.getenv("HIST_DATA_DIR", _DEFAULT_HIST_DIR))
        self.ot_dir = Path(ot_dir or os.getenv("OT_DIR", _DEFAULT_OT_DIR))
        self.connect_timeout_s = connect_timeout_s
        self.read_timeout_s = read_timeout_s

        self._client: OpcUaClient | None = None
        self._simulator: PlcSimulator | None = None
        self._background: BackgroundSimulator | None = None
        self._started_at: float | None = None
        self._alarm_registry: dict[str, dict[str, Any]] = {}

        self.mcp = MCPServer(
            name="plc-ai-agent",
            version="0.2.0",
            description="PLC AI Diagnostic & Code Agent: read OPC UA tags, alarms, "
            "history, work orders and SCL assistance for industrial PLCs.",
        )
        self._register_tools()

    # -- lifecycle --------------------------------------------------------- #

    async def start(self) -> None:
        """Start the simulator (if enabled) and connect the OPC UA client."""
        if self.use_simulator:
            simulator = PlcSimulator(endpoint=self.endpoint)
            background = BackgroundSimulator(simulator)
            background.start()
            self._simulator = simulator
            self._background = background

        client = OpcUaClient(
            endpoint=self.endpoint,
            ns=self.ns,
            connect_timeout_s=self.connect_timeout_s,
            read_timeout_s=self.read_timeout_s,
        )
        await client.connect()
        self._client = client
        self._started_at = time.monotonic()

    async def stop(self) -> None:
        """Disconnect the client and stop the simulator (idempotent)."""
        if self._client is not None:
            await self._client.disconnect()
            self._client = None
        if self._background is not None:
            self._background.stop()
            self._background = None
            self._simulator = None
        self._started_at = None

    async def __aenter__(self) -> PlcMcpServer:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    # -- delegation (in-process calls for tests/demos) --------------------- #

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """Invoke a registered tool in-process (returns the SDK result)."""
        return await self.mcp.call_tool(name, arguments)

    async def list_tools(self) -> list[Any]:
        """Registered tools with their JSON input schemas."""
        return await self.mcp.list_tools()

    # -- tool handlers ----------------------------------------------------- #

    def _require_client(self) -> OpcUaClient:
        if self._client is None:
            raise RuntimeError("server not started - call start() (or use 'async with')")
        return self._client

    def _register_tools(self) -> None:
        mcp = self.mcp

        @mcp.tool(
            name="leer_tags",
            description="Read current values of one or more PLC tags. Returns each "
            "reading with value, engineering unit, UTC timestamp and quality "
            "(1 = good, 0 = bad/uncertain).",
        )
        async def leer_tags(tags: list[str]) -> dict[str, Any]:
            readings = await self._require_client().read_tags(tags)
            return {"tags": [reading.as_dict() for reading in readings]}

        @mcp.tool(
            name="leer_estado",
            description="Health summary of the PLC connection: endpoint, mode, last "
            "scan time and uptime.",
        )
        async def leer_estado() -> dict[str, Any]:
            return self._estado()

        @mcp.tool(
            name="leer_alarmas",
            description="Evaluate the documented alarm thresholds against current tag "
            "readings and return the latched alarm list (optionally only active ones).",
        )
        async def leer_alarmas(active_only: bool = True) -> dict[str, Any]:
            return await self._leer_alarmas(active_only)

        @mcp.tool(
            name="historial_sensores",
            description="Historical series for the given tags from the local history "
            "CSV store, filterable by UTC time window and aggregatable per hour.",
        )
        async def historial_sensores(
            tags: list[str],
            start: str | None = None,
            end: str | None = None,
            agg: str = "raw",
        ) -> dict[str, Any]:
            series = load_series(self.hist_dir, tags, start, end, agg)
            return {
                "series": [
                    {"tag": item.tag, "points": [{"t": p.t, "v": p.v} for p in item.points]}
                    for item in series
                ]
            }

        @mcp.tool(
            name="crear_orden_trabajo",
            description="Create a CMMS/SAP-PM style work order for a machine. Persists "
            "a JSON document under OT_DIR; never writes to the PLC.",
        )
        async def crear_orden_trabajo(
            maquina: str,
            prioridad: str,
            descripcion: str,
            accion: str,
        ) -> dict[str, str]:
            record = create_work_order(
                maquina=maquina,
                prioridad=prioridad,
                descripcion=descripcion,
                accion=accion,
                ot_dir=self.ot_dir,
            )
            return {"id_ot": record["id_ot"], "estado": record["estado"]}

        @mcp.tool(
            name="generar_scl",
            description=(
                "Generate an IEC 61131-3 SCL FUNCTION_BLOCK from a named template. "
                "Available templates with their parameter keys — use the exact key: "
                "proteccion_termica (limite, histeresis), "
                "supervision_presion (presion_alta, presion_baja), "
                "supervision_velocidad (velocidad_alta, velocidad_baja), "
                "supervision_corriente (corriente_max, corriente_retorno), "
                "supervision_vibracion (vibracion_max, vibracion_histeresis), "
                "control_nivel_tanque (nivel_alto, nivel_bajo, nivel_medio), "
                "control_arranque_parada (no numeric params), "
                "acumulador_horas (no numeric params). "
                "Template names are resolved tolerant to typos and language "
                "variants (e.g. 'proteccion_thermica' resolves to "
                "'proteccion_termica'). "
                "'contexto' accepts EITHER free text OR a JSON object with "
                "template parameters; unrecognised keys are ignored with a warning."
            ),
        )
        async def generar_scl(
            objetivo: str,
            contexto: str | dict[str, Any] = "",
            plantilla: str = "proteccion_termica",
        ) -> dict[str, Any]:
            try:
                scl, advertencias = generate_scl(objetivo, contexto, plantilla)
            except Exception as exc:
                log.warning("generar_scl failed unexpectedly: %s", exc, exc_info=True)
                return {"scl": "", "advertencias": [f"error: {exc}"]}
            return {"scl": scl, "advertencias": advertencias}

        @mcp.tool(
            name="validar_scl",
            description="Structurally validate IEC 61131-3 SCL source: balanced "
            "FUNCTION_BLOCK/IF/VAR blocks, balanced brackets, ':=' assignments and "
            "statement semicolons.",
        )
        async def validar_scl(scl: str) -> dict[str, Any]:
            return validate_scl(scl).as_dict()

    def _estado(self) -> dict[str, Any]:
        ms = 0.0
        if self._simulator is not None:
            ms = round(self._simulator.poll_interval * 1000.0 * self._simulator.time_scale, 1)
        else:
            ms = round(self._require_client().read_timeout_s * 1000.0, 1)
        uptime = round(time.monotonic() - self._started_at, 1) if self._started_at else 0.0
        return {
            "plc": self.endpoint,
            "mode": "SIMULATOR" if self._simulator is not None else "OPCUA",
            "last_scan_ms": ms,
            "uptime_s": uptime,
        }

    async def _leer_alarmas(self, active_only: bool) -> dict[str, Any]:
        client = self._require_client()
        tags = self._simulator.tag_names() if self._simulator is not None else _MONITORED_TAGS
        readings = await client.read_tags(list(tags))
        tripped = detect_alarms(readings)

        # Latch cycle: clear every active flag, then re-arm the tripped rules.
        # Non-tripped rules keep their history (id/since) but turn inactive.
        for entry in self._alarm_registry.values():
            entry["active"] = False
        now = datetime.now(UTC)
        for draft in tripped:
            key = f"{draft['tag']}|{draft['level']}"
            existing = self._alarm_registry.get(key)
            if existing is not None:
                existing["active"] = True
            else:
                self._alarm_registry[key] = {
                    "id": uuid.uuid4().hex[:8],
                    **draft,
                    "since": now.isoformat(),
                    "active": True,
                }

        alarms = [
            {field: entry[field] for field in ("id", "tag", "level", "text", "since")}
            for entry in self._alarm_registry.values()
            if entry["active"] or not active_only
        ]
        alarms.sort(key=lambda item: item["since"])
        return {"alarms": alarms}


def main() -> None:
    """Run the server over stdio from environment configuration."""
    server = PlcMcpServer()

    async def _serve() -> None:
        async with server:
            await server.mcp.run_stdio_async()

    asyncio.run(_serve())


if __name__ == "__main__":  # pragma: no cover - exercised via stdio clients
    main()
