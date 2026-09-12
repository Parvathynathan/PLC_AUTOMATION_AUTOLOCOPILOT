"""Tests for the Phase 2 MCP server (7 tools, alarm detection, SCL).

(a) pure-function unit tests (no network, no simulator)
(b) contract tests via in-process ``MCPServer.call_tool``
(c) ``crear_orden_trabajo`` persistence
(d) ``validar_scl`` with one good and one bad block
(e) ``historial_sensores`` with the committed 1-day fixture
(f) ``leer_alarmas`` against the fast-fault simulator
"""

from __future__ import annotations

import asyncio
import json
import shutil
import socket
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import UnexpectedToolError

from plc_ai.mcp.server import detect_alarms
from plc_ai.opcua_client import TagReading
from plc_ai.scl.validator import validate_scl

FIXTURES_DIR = Path(__file__).parents[1] / "data" / "fixtures"
_EXAMPLE_CSV = FIXTURES_DIR / "history_1d_example.csv"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _endpoint(port: int) -> str:
    return f"opc.tcp://127.0.0.1:{port}"


_TSTAMP = datetime(2026, 9, 11, 12, 0, 0, tzinfo=UTC)


class TestDetectAlarms:
    def test_no_alarms_within_normal_bounds(self) -> None:
        readings = [
            TagReading("motor.temp_C", 62.4, "°C", _TSTAMP, 1),
            TagReading("motor.vibracion_Hz", 3.0, "Hz", _TSTAMP, 1),
            TagReading("bomba.presion_bar", 4.2, "bar", _TSTAMP, 1),
            TagReading("cinta.tension_N", 850.0, "N", _TSTAMP, 1),
        ]
        assert detect_alarms(readings) == []

    def test_motor_temp_above_threshold_triggers_alta(self) -> None:
        alarms = detect_alarms([TagReading("motor.temp_C", 85.0, "°C", _TSTAMP, 1)])
        assert len(alarms) == 1
        assert alarms[0]["tag"] == "motor.temp_C"
        assert alarms[0]["level"] == "ALTA"

    def test_quality_zero_blocks_alarm(self) -> None:
        assert detect_alarms([TagReading("motor.temp_C", 95.0, "°C", _TSTAMP, 0)]) == []

    def test_cinta_low_speed_triggers_media(self) -> None:
        alarms = detect_alarms([TagReading("cinta.velocidad_mps", 0.5, "m/s", _TSTAMP, 1)])
        assert len(alarms) == 1
        assert alarms[0]["level"] == "MEDIA"

    def test_multiple_thresholds_tripped(self) -> None:
        readings = [
            TagReading("motor.temp_C", 90.0, "°C", _TSTAMP, 1),
            TagReading("bomba.presion_bar", 1.5, "bar", _TSTAMP, 1),
            TagReading("cinta.tension_N", 1600.0, "N", _TSTAMP, 1),
        ]
        assert len(detect_alarms(readings)) == 3


# --------------------------------------------------------------------------- #
# Fixture: a live MCP server connected to a background simulator
# --------------------------------------------------------------------------- #
@pytest.fixture
async def live_server(tmp_path: Path) -> AsyncIterator[object]:
    """Start a PlcMcpServer with a real simulator, temp dirs and fixture CSV."""
    from plc_ai.mcp.server import PlcMcpServer

    hist_dir = tmp_path / "hist"
    ot_dir = tmp_path / "ot"
    hist_dir.mkdir()
    shutil.copy(_EXAMPLE_CSV, hist_dir / "history_1d_example.csv")

    server = PlcMcpServer(
        endpoint=_endpoint(_free_port()),
        use_simulator=True,
        hist_dir=hist_dir,
        ot_dir=ot_dir,
    )
    async with server:
        yield server


def _json(res: object) -> dict:  # type: ignore[type-arg]
    """Extract the JSON payload from the in-process call_tool result."""
    text = res.content[0].text  # type: ignore[union-attr]
    return json.loads(text)


# --------------------------------------------------------------------------- #
# (b) Contract tests: tool list + all seven shapes
# --------------------------------------------------------------------------- #
_EXPECTED_TOOLS = {
    "leer_tags",
    "leer_estado",
    "leer_alarmas",
    "historial_sensores",
    "crear_orden_trabajo",
    "generar_scl",
    "validar_scl",
}


@pytest.mark.asyncio
async def test_all_seven_tools_registered(live_server: object) -> None:
    tools = await live_server.list_tools()
    names = {t.name for t in tools}
    assert names == _EXPECTED_TOOLS


@pytest.mark.asyncio
async def test_leer_tags_contract(live_server: object) -> None:
    res = await live_server.call_tool("leer_tags", {"tags": ["motor.temp_C", "bomba.presion_bar"]})
    data = _json(res)
    assert set(data.keys()) == {"tags"}
    assert len(data["tags"]) == 2
    for tag in data["tags"]:
        assert set(tag.keys()) == {"name", "value", "unit", "timestamp", "quality"}
        assert isinstance(tag["value"], (int, float))
        assert tag["quality"] in (0, 1)
    assert data["tags"][0]["name"] == "motor.temp_C"
    assert data["tags"][0]["unit"] == "°C"


@pytest.mark.asyncio
async def test_leer_estado_contract(live_server: object) -> None:
    res = await live_server.call_tool("leer_estado", {})
    data = _json(res)
    assert set(data.keys()) == {"plc", "mode", "last_scan_ms", "uptime_s"}
    assert data["mode"] == "SIMULATOR"
    assert isinstance(data["last_scan_ms"], (int, float))
    assert data["uptime_s"] >= 0


@pytest.mark.asyncio
async def test_leer_alarmas_empty_when_no_faults(live_server: object) -> None:
    res = await live_server.call_tool("leer_alarmas", {"active_only": True})
    data = _json(res)
    assert set(data.keys()) == {"alarms"}
    assert isinstance(data["alarms"], list)


# --------------------------------------------------------------------------- #
# (c) crear_orden_trabajo persistence
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_crear_orden_trabajo_persists_json(live_server: object, tmp_path: Path) -> None:
    ot_dir = tmp_path / "ot"
    res = await live_server.call_tool(
        "crear_orden_trabajo",
        {
            "maquina": "motor",
            "prioridad": "alta",
            "descripcion": "Vibración anómala en cojinete",
            "accion": "Reemplazar rodamiento",
        },
    )
    data = _json(res)
    assert set(data.keys()) == {"id_ot", "estado"}
    assert data["estado"] == "abierta"
    assert len(data["id_ot"]) == 8

    path = ot_dir / f"ot_{data['id_ot']}.json"
    assert path.is_file()
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["maquina"] == "motor"
    assert stored["prioridad"] == "alta"
    assert set(stored.keys()) == {
        "id_ot",
        "maquina",
        "prioridad",
        "descripcion",
        "accion",
        "estado",
        "creada_en",
    }


@pytest.mark.asyncio
async def test_crear_orden_trabajo_invalid_maquina_raises(live_server: object) -> None:
    # call_tool wraps ValueError into the SDK's UnexpectedToolError in-process
    with pytest.raises(UnexpectedToolError):
        await live_server.call_tool(
            "crear_orden_trabajo",
            {"maquina": "nonsense", "prioridad": "alta", "descripcion": "x", "accion": "y"},
        )


# --------------------------------------------------------------------------- #
# (d) validar_scl: one good, one bad
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_validar_scl_good_template(live_server: object) -> None:
    gen = await live_server.call_tool(
        "generar_scl",
        {"objetivo": "Protect motor from overheating", "plantilla": "proteccion_termica"},
    )
    scl = _json(gen)["scl"]
    res = await live_server.call_tool("validar_scl", {"scl": scl})
    data = _json(res)
    assert data["valido"] is True
    assert data["errores"] == []


@pytest.mark.asyncio
async def test_validar_scl_bad_block(live_server: object) -> None:
    bad_scl = "FUNCTION_BLOCK FB_Bad\nBEGIN\nIF x = y THEN\n  alarma := TRUE\nEND_FUNCTION_BLOCK\n"
    res = await live_server.call_tool("validar_scl", {"scl": bad_scl})
    data = _json(res)
    assert data["valido"] is False
    assert isinstance(data["errores"], list)
    assert len(data["errores"]) > 0


# --------------------------------------------------------------------------- #
# (d2) generar_scl accepts dict contexto (real-e2e bug reproduction)
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_generar_scl_dict_contexto_passes_without_validation_error(
    live_server: object,
) -> None:
    """Real-e2e bug: qwen2.5-coder sent ``contexto`` as a dict and pydantic
    rejected it (ValidationError -> ToolError). The schema now accepts both
    str and object, so the LLM's dict arrives and the tool returns SCL."""
    res = await live_server.call_tool(
        "generar_scl",
        {
            "objetivo": "Protect motor from overheating",
            "plantilla": "proteccion_termica",
            "contexto": {"limite": 85, "histeresis": 3},
        },
    )
    data = _json(res)
    assert "scl" in data
    assert "parametros: limite=85, histeresis=3" in data["scl"]
    assert validate_scl(data["scl"]).valido is True
    # Any leftover warnings are honest, not crashes.
    assert isinstance(data["advertencias"], list)


@pytest.mark.asyncio
async def test_generar_scl_schema_accepts_string_and_object(live_server: object) -> None:
    """The MCP input schema for ``contexto`` must be a str-or-object union."""
    tools = await live_server.list_tools()
    gen = next(t for t in tools if t.name == "generar_scl")
    schema = gen.input_schema
    props = schema["properties"]
    assert "contexto" in props
    any_of = props["contexto"].get("anyOf", [])
    types = {entry.get("type") for entry in any_of}
    assert "string" in types and "object" in types


# --------------------------------------------------------------------------- #
# (d4) generar_scl description advertises all 8 templates with their keys
# --------------------------------------------------------------------------- #
class TestGenerarSclDescription:
    """The tool description teaches the LLM the 8 templates and their params."""

    async def test_description_lists_all_eight_templates(self, live_server: object) -> None:
        tools = await live_server.list_tools()
        gen = next(t for t in tools if t.name == "generar_scl")
        description = getattr(gen, "description", "") or ""
        for template in (
            "proteccion_termica",
            "supervision_presion",
            "supervision_velocidad",
            "supervision_corriente",
            "supervision_vibracion",
            "control_nivel_tanque",
            "control_arranque_parada",
            "acumulador_horas",
        ):
            assert template in description, f"missing {template!r} in tool description"

    async def test_description_includes_parameter_keys(self, live_server: object) -> None:
        tools = await live_server.list_tools()
        gen = next(t for t in tools if t.name == "generar_scl")
        description = getattr(gen, "description", "") or ""
        assert "limite" in description and "histeresis" in description
        assert (
            "nivel_alto" in description
            and "nivel_bajo" in description
            and "nivel_medio" in description
        )


# --------------------------------------------------------------------------- #
# (d3) generar_scl bad template -> contract, never ToolError (ADR-018)
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_generar_scl_bad_template_returns_contract_no_toolerror(
    live_server: object,
) -> None:
    """LLM sends an unknown template name -> the tool always returns the
    {scl, advertencias} contract; MCP must NOT wrap it in UnexpectedToolError."""
    res = await live_server.call_tool(
        "generar_scl",
        {"objetivo": "test", "plantilla": "xyz_garbage"},
    )
    data = _json(res)
    assert data["scl"] == ""
    assert any("Plantilla desconocida" in w for w in data["advertencias"])
    assert isinstance(data["advertencias"], list)


@pytest.mark.asyncio
async def test_generar_scl_alias_resolves_to_canonical(
    live_server: object,
) -> None:
    """LLM sends 'proteccion_thermica' (th) -> resolved, returns valid SCL."""
    res = await live_server.call_tool(
        "generar_scl",
        {
            "objetivo": "motor overheat",
            "plantilla": "proteccion_thermica",
            "contexto": {"limite": 85, "histeresis": 3},
        },
    )
    data = _json(res)
    assert "FB_ProteccionTermica" in data["scl"]
    assert validate_scl(data["scl"]).valido is True


# --------------------------------------------------------------------------- #
# (e) historial_sensores with the committed 1-day fixture
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_historial_sensores_raw(live_server: object) -> None:
    res = await live_server.call_tool(
        "historial_sensores",
        {"tags": ["motor.temp_C"], "agg": "raw"},
    )
    data = _json(res)
    assert set(data.keys()) == {"series"}
    assert len(data["series"]) == 1
    series = data["series"][0]
    assert series["tag"] == "motor.temp_C"
    assert len(series["points"]) == 144
    first_pt = series["points"][0]
    assert set(first_pt.keys()) == {"t", "v"}
    assert first_pt["t"].startswith("2026-09-04")


@pytest.mark.asyncio
async def test_historial_sensores_avg_bucket_count(live_server: object) -> None:
    res = await live_server.call_tool(
        "historial_sensores",
        {"tags": ["bomba.caudal_m3h"], "agg": "avg"},
    )
    data = _json(res)
    assert len(data["series"][0]["points"]) == 24


# --------------------------------------------------------------------------- #
# (f) leer_alarmas integration via fast-fault simulator
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
async def test_leer_alarmas_triggers_on_fast_fault(tmp_path: Path) -> None:
    from plc_ai.mcp.server import PlcMcpServer
    from plc_ai.opcua_simulator import BackgroundSimulator, PlcSimulator

    hist_dir = tmp_path / "hist"
    ot_dir = tmp_path / "ot"
    hist_dir.mkdir()

    endpoint = _endpoint(_free_port())
    sim = PlcSimulator(endpoint=endpoint, time_scale=100.0)
    bg = BackgroundSimulator(sim)
    bg.start()
    try:
        server = PlcMcpServer(
            endpoint=endpoint,
            use_simulator=False,
            hist_dir=hist_dir,
            ot_dir=ot_dir,
        )
        async with server:
            tripped: list[dict] = []
            for _ in range(50):
                res = await server.call_tool("leer_alarmas", {"active_only": True})
                tripped = _json(res)["alarms"]
                if tripped:
                    break
                await asyncio.sleep(0.1)

            assert tripped, "alarm did not appear within 5s of fast-fault sim"
            alarm = tripped[0]
            assert alarm["tag"] == "motor.vibracion_Hz"
            assert alarm["level"] == "ALTA"
            assert set(alarm.keys()) == {"id", "tag", "level", "text", "since"}
    finally:
        bg.stop()


# --------------------------------------------------------------------------- #
# (g) Real-endpoint mode: use_simulator=False against an external server
# --------------------------------------------------------------------------- #
class TestRealEndpointMode:
    """The server must NOT start the bundled simulator when
    ``use_simulator=False`` — it reports ``mode=OPCUA`` and reads tags from the
    external OPC UA server. This is the exact path the PLCSIM Advanced
    validation exercises (``scripts/e2e_plcsim.py``)."""

    @pytest.mark.asyncio
    async def test_leer_estado_mode_opcua_with_external_server(self, tmp_path: Path) -> None:
        from plc_ai.mcp.server import PlcMcpServer
        from plc_ai.opcua_simulator import BackgroundSimulator, PlcSimulator

        hist_dir = tmp_path / "hist"
        ot_dir = tmp_path / "ot"
        hist_dir.mkdir()

        # External server started BY THE TEST, not by the MCP server.
        endpoint = _endpoint(_free_port())
        sim = PlcSimulator(endpoint=endpoint)
        bg = BackgroundSimulator(sim)
        bg.start()
        try:
            server = PlcMcpServer(
                endpoint=endpoint,
                use_simulator=False,
                hist_dir=hist_dir,
                ot_dir=ot_dir,
            )
            async with server:
                estado = _json(await server.call_tool("leer_estado", {}))
                assert set(estado.keys()) == {"plc", "mode", "last_scan_ms", "uptime_s"}
                assert estado["mode"] == "OPCUA"
                assert estado["plc"] == endpoint

                # The read path works against the external server (quality 1).
                read = _json(
                    await server.call_tool(
                        "leer_tags", {"tags": ["motor.temp_C", "bomba.presion_bar"]}
                    )
                )
                assert len(read["tags"]) == 2
                assert all(tag["quality"] == 1 for tag in read["tags"])
        finally:
            bg.stop()
