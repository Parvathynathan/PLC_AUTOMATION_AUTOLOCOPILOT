"""Tests for the OPC UA client (read_tags, error handling, quality mapping).

Uses the default ``running_server`` fixture (simulator in a background thread)
and a ``fast_fault_server`` for live-fault scenarios over real TCP.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from plc_ai.opcua_client import (
    OpcUaClient,
    OpcUaConnectionError,
    TagReadError,
    TagReading,
    status_is_good,
)

# --------------------------------------------------------------------------- #
# Pure functions (no sockets)
# --------------------------------------------------------------------------- #


def test_status_is_good_normalizes_opcua_codecs():
    assert status_is_good(0) is True  # 0x00 = Good
    assert status_is_good(0x40000000) is False  # 0x40 = Uncertain severity
    assert status_is_good(0x80000000) is False  # 0x80 = Bad severity
    assert status_is_good(0xC0000000) is False  # 0xC0 = Bad severity


def test_tag_reading_as_dict_round_trips_fields():
    ts = datetime(2026, 9, 11, 12, 34, 56, tzinfo=UTC)
    reading = TagReading(name="motor.temp_C", value=72.3, unit="°C", timestamp=ts, quality=1)
    d = reading.as_dict()
    assert d["name"] == "motor.temp_C"
    assert d["value"] == 72.3
    assert d["unit"] == "°C"
    assert d["quality"] == 1
    assert "T" in d["timestamp"]  # ISO-8601


def test_tag_reading_is_frozen():
    ts = datetime.now(UTC)
    reading = TagReading(name="x", value=1.0, unit="", timestamp=ts, quality=1)
    with pytest.raises(AttributeError):
        reading.value = 999.0  # type: ignore[misc]


# --------------------------------------------------------------------------- #
# Integration: client against a live simulator (real TCP)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_connect_and_read_single_tag(running_server):
    async with OpcUaClient(endpoint=running_server.endpoint) as client:
        readings = await client.read_tags(["motor.vibracion_Hz"])
        assert len(readings) == 1
        r = readings[0]
        assert r.name == "motor.vibracion_Hz"
        assert r.unit == "Hz"
        assert isinstance(r.value, float)
        assert r.quality == 1


@pytest.mark.asyncio
async def test_read_all_ten_tags(running_server):
    all_tags = [
        "motor.vibracion_Hz",
        "motor.temp_C",
        "motor.rpm",
        "motor.corriente_A",
        "bomba.presion_bar",
        "bomba.caudal_m3h",
        "bomba.temp_C",
        "cinta.velocidad_mps",
        "cinta.tension_N",
        "cinta.horas_operacion",
    ]
    async with OpcUaClient(endpoint=running_server.endpoint) as client:
        readings = await client.read_tags(all_tags)
        assert len(readings) == 10
        assert all(r.quality == 1 for r in readings)
        units = {r.name: r.unit for r in readings}
        assert units["motor.vibracion_Hz"] == "Hz"
        assert units["bomba.presion_bar"] == "bar"
        assert units["cinta.horas_operacion"] == "h"


@pytest.mark.asyncio
async def test_unit_is_cached_after_first_read(running_server):
    async with OpcUaClient(endpoint=running_server.endpoint) as client:
        await client.read_tags(["motor.rpm"])
        assert "motor.rpm" in client._unit_cache
        assert client._unit_cache["motor.rpm"] == "rpm"


@pytest.mark.asyncio
async def test_leer_tags_is_alias_for_read_tags(running_server):
    async with OpcUaClient(endpoint=running_server.endpoint) as client:
        via_alias = await client.leer_tags(["bomba.presion_bar"])
        assert via_alias[0].unit == "bar"


@pytest.mark.asyncio
async def test_read_unknown_tag_raises_tag_read_error(running_server):
    async with OpcUaClient(endpoint=running_server.endpoint) as client:
        with pytest.raises(TagReadError, match="no_such_tag"):
            await client.read_tags(["motor.no_such_tag"])


@pytest.mark.asyncio
async def test_read_before_connect_raises_connection_failed():
    client = OpcUaClient(endpoint="opc.tcp://127.0.0.1:99999")
    with pytest.raises(OpcUaConnectionError, match="not connected"):
        await client.read_tags(["motor.rpm"])


@pytest.mark.asyncio
async def test_connect_to_dead_endpoint_raises_connection_failed():
    client = OpcUaClient(endpoint="opc.tcp://127.0.0.1:1", connect_timeout_s=1.0)
    with pytest.raises(OpcUaConnectionError):
        await client.connect()


@pytest.mark.asyncio
async def test_values_within_global_sane_bounds(running_server):
    """Every tag read must fall inside [min_value, max_value] from the spec."""
    from plc_ai.opcua_simulator import DEFAULT_SPECS

    all_tags = [f"{spec.name}.{tag.name}" for spec in DEFAULT_SPECS for tag in spec.tags]
    expected_bounds = {
        f"{spec.name}.{tag.name}": (tag.min_value, tag.max_value)
        for spec in DEFAULT_SPECS
        for tag in spec.tags
    }
    async with OpcUaClient(endpoint=running_server.endpoint) as client:
        readings = await client.read_tags(all_tags)
        for r in readings:
            lo, hi = expected_bounds[r.name]
            assert lo <= r.value <= hi, f"{r.name}={r.value} outside [{lo}, {hi}]"


@pytest.mark.asyncio
async def test_fast_fault_server_shows_fault_within_seconds(fast_fault_server):
    """At 100x speed, a fault must appear on the OPC UA wire within a few seconds."""
    async with OpcUaClient(endpoint=fast_fault_server.endpoint, read_timeout_s=1.0) as client:
        observed_vib: list[float] = []
        for _ in range(40):
            reading = (await client.read_tags(["motor.vibracion_Hz"]))[0]
            observed_vib.append(float(reading.value))
            if any(v > 6.0 for v in observed_vib):
                break
            await asyncio.sleep(0.05)
        assert any(v > 6.0 for v in observed_vib), f"no fault observed: {observed_vib}"
