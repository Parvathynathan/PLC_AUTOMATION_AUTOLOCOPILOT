"""Tests for the OPC UA simulator (data generation + full server round-trip).

Split into two families:

- **Pure-function tests** on :func:`compute_tag_value`: determinism, types,
  bounds and the injected-fault behaviour with the fixed seed.  Fast and
  deterministic, no sockets involved.
- **Integration tests** against a real running simulator (background thread)
  through the OPC UA client: node discovery, value read-back, units via the
  Description attribute, and observing a live injected fault on the wire.
"""

from __future__ import annotations

import asyncio
import socket as _socket

import pytest

from plc_ai.opcua_client import OpcUaClient
from plc_ai.opcua_simulator import (
    BOMBA_SPEC,
    CINTA_SPEC,
    DEFAULT_SEED,
    DEFAULT_SPECS,
    MOTOR_SPEC,
    BackgroundSimulator,
    PlcSimulator,
    compute_tag_value,
)

EXPECTED_TAG_LAYOUT: dict[str, dict[str, str]] = {
    "motor": {"vibracion_Hz": "Hz", "temp_C": "°C", "rpm": "rpm", "corriente_A": "A"},
    "bomba": {"presion_bar": "bar", "caudal_m3h": "m3/h", "temp_C": "°C"},
    "cinta": {"velocidad_mps": "m/s", "tension_N": "N", "horas_operacion": "h"},
}


def _find_tag(machine, name):
    for tag in machine.tags:
        if tag.name == name:
            return tag
    raise AssertionError(f"tag {name!r} not found in machine {machine.name!r}")


# --------------------------------------------------------------------------- #
# Spec layout
# --------------------------------------------------------------------------- #


def test_default_park_has_three_machines_with_expected_tags():
    machines = {spec.name: spec for spec in DEFAULT_SPECS}
    assert set(machines) == {"motor", "bomba", "cinta"}

    for machine_name, expected in EXPECTED_TAG_LAYOUT.items():
        machine = machines[machine_name]
        assert {tag.name: tag.unit for tag in machine.tags} == expected

        for tag in machine.tags:
            assert tag.kind in {"float", "int"}
            assert tag.min_value <= tag.max_value


def test_horas_operacion_is_the_only_integer_tag():
    int_tags = [
        (machine.name, tag.name)
        for machine in DEFAULT_SPECS
        for tag in machine.tags
        if tag.kind == "int"
    ]
    assert int_tags == [("cinta", "horas_operacion")]


def test_every_fault_kind_is_declared_by_matching_tags():
    for machine in DEFAULT_SPECS:
        for fault in machine.faults:
            affected = [tag.name for tag in machine.tags if tag.fault_kind == fault.kind]
            assert affected, f"fault {fault.kind} on {machine.name} affects no tag"


# --------------------------------------------------------------------------- #
# Pure compute function: determinism, types, bounds
# --------------------------------------------------------------------------- #


def test_compute_is_deterministic_with_fixed_seed():
    motor = MOTOR_SPEC
    vib = _find_tag(motor, "vibracion_Hz")
    assert compute_tag_value(motor, vib, 7.42, DEFAULT_SEED) == compute_tag_value(
        motor, vib, 7.42, DEFAULT_SEED
    )
    # A different seed produces (almost surely) a different draw.
    assert compute_tag_value(motor, vib, 7.42, DEFAULT_SEED) != compute_tag_value(
        motor, vib, 7.42, DEFAULT_SEED + 1
    )


def test_compute_returns_float_for_float_tags_and_int_for_counter():
    for machine in DEFAULT_SPECS:
        for tag in machine.tags:
            value = compute_tag_value(machine, tag, 3.33, DEFAULT_SEED)
            if tag.kind == "int":
                assert isinstance(value, int)
            else:
                assert isinstance(value, float)


def test_compute_always_within_engineered_bounds():
    for machine in DEFAULT_SPECS:
        for tag in machine.tags:
            for t in (0.0, 61.7, 123.45, 200.0, 500.0, 9999.0):
                value = compute_tag_value(machine, tag, t, DEFAULT_SEED)
                assert tag.min_value <= value <= tag.max_value, (
                    f"{machine.name}.{tag.name} at t={t}: {value} out of bounds"
                )


def test_operating_hours_counter_accumulates():
    cinta = CINTA_SPEC
    horas = _find_tag(cinta, "horas_operacion")
    t0 = compute_tag_value(cinta, horas, 0.0, DEFAULT_SEED)
    t1 = compute_tag_value(cinta, horas, 3600.0, DEFAULT_SEED)
    assert t1 > t0
    assert t1 - t0 >= 60  # +1 h per simulated minute


# --------------------------------------------------------------------------- #
# Injected fault behaviour (pure function, fixed seed)
# --------------------------------------------------------------------------- #


def test_no_fault_signals_shortly_after_start():
    motor = MOTOR_SPEC
    vib = _find_tag(motor, "vibracion_Hz")
    temp = _find_tag(motor, "temp_C")
    assert compute_tag_value(motor, vib, 5.0, DEFAULT_SEED) < 5.0
    assert compute_tag_value(motor, temp, 5.0, DEFAULT_SEED) < 70.0


def test_motor_bearing_fault_lifts_vibration_and_drops_rpm():
    motor = MOTOR_SPEC
    vib = _find_tag(motor, "vibracion_Hz")
    rpm = _find_tag(motor, "rpm")

    healthy = compute_tag_value(motor, vib, 5.0, DEFAULT_SEED)
    faulty = compute_tag_value(motor, vib, 135.0, DEFAULT_SEED)  # mid fault window
    # Healthy envelope never exceeds ~3.8 (baseline+amp+drift+3σ); a real
    # bearing fault pushes the tag toward the 3x gain of its fault recipe.
    assert faulty > 6.0, f"vibration did not spike: healthy={healthy}, faulty={faulty}"
    assert faulty > healthy

    rpm_healthy = compute_tag_value(motor, rpm, 5.0, DEFAULT_SEED)
    rpm_faulty = compute_tag_value(motor, rpm, 135.0, DEFAULT_SEED)
    assert rpm_faulty < rpm_healthy


def test_motor_thermal_runaway_raises_temperature_and_current():
    motor = MOTOR_SPEC
    temp = _find_tag(motor, "temp_C")
    corriente = _find_tag(motor, "corriente_A")

    base_temp = compute_tag_value(motor, temp, 5.0, DEFAULT_SEED)
    fault_temp = compute_tag_value(motor, temp, 170.0, DEFAULT_SEED)
    assert fault_temp > base_temp + 10.0

    base_amp = compute_tag_value(motor, corriente, 5.0, DEFAULT_SEED)
    fault_amp = compute_tag_value(motor, corriente, 170.0, DEFAULT_SEED)
    assert fault_amp > base_amp


def test_bomba_cavitation_drops_pressure_and_flow():
    bomba = BOMBA_SPEC
    presion = _find_tag(bomba, "presion_bar")
    caudal = _find_tag(bomba, "caudal_m3h")

    healthy_p = compute_tag_value(bomba, presion, 5.0, DEFAULT_SEED)
    faulty_p = compute_tag_value(bomba, presion, 255.0, DEFAULT_SEED)
    assert faulty_p < healthy_p * 0.85

    healthy_q = compute_tag_value(bomba, caudal, 5.0, DEFAULT_SEED)
    faulty_q = compute_tag_value(bomba, caudal, 255.0, DEFAULT_SEED)
    assert faulty_q < healthy_q


def test_fault_fully_recovers_after_window():
    motor = MOTOR_SPEC
    vib = _find_tag(motor, "vibracion_Hz")
    after = compute_tag_value(motor, vib, 300.0, DEFAULT_SEED)
    assert after < 5.0, "fault leaked past its window"


# --------------------------------------------------------------------------- #
# Full round-trip: simulator server + OPC UA client (real TCP)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_namespace_index_is_two(running_server):
    """The default simulator publishes its nodes under ns=2 (spec contract)."""
    assert running_server.simulator.namespace_idx == 2


@pytest.mark.asyncio
async def test_all_tags_readable_with_units_and_quality(running_server):
    async with OpcUaClient(endpoint=running_server.endpoint) as client:
        batches = []
        for machine in ("motor", "bomba", "cinta"):
            batch = await client.read_tags([f"{machine}.{t}" for t in EXPECTED_TAG_LAYOUT[machine]])
            batches.extend(batch)

        assert len(batches) == 10
        for reading in batches:
            machine, tag = reading.name.split(".", 1)
            expected_unit = EXPECTED_TAG_LAYOUT[machine][tag]
            assert reading.unit == expected_unit, reading.as_dict()
            assert reading.quality == 1, reading.as_dict()
            assert reading.timestamp is not None
            assert reading.value is not None


@pytest.mark.asyncio
async def test_read_types_match_spec(running_server):
    async with OpcUaClient(endpoint=running_server.endpoint) as client:
        int_reading = (await client.read_tags(["cinta.horas_operacion"]))[0]
        assert isinstance(int_reading.value, int)
        float_readings = await client.read_tags(
            ["motor.rpm", "bomba.presion_bar", "cinta.tension_N"]
        )
        assert all(isinstance(r.value, float) for r in float_readings)


@pytest.mark.asyncio
async def test_live_fault_is_observable_over_opcua(fast_fault_server):
    """At 100x speed the motor bearing fault plays in ~1.2s of wall time.

    We poll the vibration tag and must observe a clear spike above the
    healthy envelope, then poll temperature and observe the runaway.
    """
    async with OpcUaClient(endpoint=fast_fault_server.endpoint) as client:
        vib_samples: list[float] = []
        temp_samples: list[float] = []
        for _ in range(60):
            readings = await client.read_tags(["motor.vibracion_Hz", "motor.temp_C"])
            vib_samples.append(float(readings[0].value))
            temp_samples.append(float(readings[1].value))
            if any(v > 6.0 for v in vib_samples) and any(t > 72.0 for t in temp_samples):
                break
            await asyncio.sleep(0.05)

        assert any(v > 6.0 for v in vib_samples), f"no vibration spike seen: {vib_samples}"
        assert any(t > 72.0 for t in temp_samples), f"no temperature rise seen: {temp_samples}"
        # The fault is a *regime change*, not the ambient floor.
        assert min(vib_samples[:3]) < 5.0, "ambient vibration already at fault level"


@pytest.mark.asyncio
async def test_simulator_restart_is_clean():
    """A freshly restarted simulator on the same endpoint serves fresh data."""
    with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    endpoint = f"opc.tcp://127.0.0.1:{port}"

    sim = PlcSimulator(endpoint=endpoint)
    bg = BackgroundSimulator(sim)
    bg.start()
    try:
        async with OpcUaClient(endpoint=endpoint) as client:
            reading = (await client.read_tags(["motor.rpm"]))[0]
            assert 1000.0 < reading.value < 1600.0
    finally:
        bg.stop()

    # Second life on the same port.
    sim2 = PlcSimulator(endpoint=endpoint)
    bg2 = BackgroundSimulator(sim2)
    bg2.start()
    try:
        async with OpcUaClient(endpoint=endpoint) as client:
            reading = (await client.read_tags(["motor.rpm"]))[0]
            assert 1000.0 < reading.value < 1600.0
    finally:
        bg2.stop()
