"""OPC UA simulator for industrial PLC data (Phase 1).

Provides a deterministic, in-process OPC UA server that emulates three
industrial machines (``motor``, ``bomba``, ``cinta``) with a tag set that
mirrors what a monitoring client would find on a real PLC:

- Every tag lives at a standard NodeId ``ns=2;s=<machine>.<tag>`` (the same
  scheme a client uses against a real S7-1500 OPC UA server).
- Values follow *physiological* base curves (sine + slow drift + seeded noise)
  with **injected fault events** so the future diagnostic/MCP layer can be
  evaluated against known failure signatures.
- A fixed seed (default ``seed=42``) makes every run reproducible, which keeps
  tests and CI deterministic.

The physical-layer mapping is faithful to a real PLC:

- float tags are published as ``Float32`` (the S7 ``REAL`` type) via
  ``ua.VariantType.Float``;
- the ``horas_operacion`` counter is published as ``Int32``;
- each tag carries its engineering unit in the OPC UA *Description* attribute
  (a real S7-1500 tag table does the same, and the client reads it there).

The machine park has 10 tags: ``motor`` (4), ``bomba`` (3), ``cinta`` (3).

The server busy-loops at ``poll_interval`` (default 50 ms → data refresh
comparable to a real PLC poll cycle of ~30–100 ms per read).

Example:
    .. code-block:: python

        sim = PlcSimulator(endpoint="opc.tcp://127.0.0.1:4840", seed=42)
        background = BackgroundSimulator(sim)
        background.start()
        # ... talk to the server with an OpcUaClient ...
        background.stop()
"""

from __future__ import annotations

import asyncio
import math
import random
import threading
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Literal

from asyncua import Server, ua

__all__ = [
    "FaultEvent",
    "MachineSpec",
    "PlcSimulator",
    "BackgroundSimulator",
    "TagSpec",
    "DEFAULT_SPECS",
    "NAMESPACE_URI",
    "compute_tag_value",
    "tag_node_ids",
]

NAMESPACE_URI = "urn:plc-ai:simulator"
DEFAULT_ENDPOINT = "opc.tcp://127.0.0.1:4840"
DEFAULT_SEED = 42
"""Default random seed. Tests depend on it; do not change without updating tests."""


@dataclass(frozen=True, slots=True)
class FaultEvent:
    """A time-boxed failure injected into one or more tags of a machine."""

    start_s: float
    """Simulation time (seconds since server start) when the fault begins."""
    duration_s: float
    """How long the fault lasts, in simulation seconds."""
    kind: str
    """Fault identifier; tags declare which kinds affect them (see TagSpec)."""


@dataclass(frozen=True, slots=True)
class TagSpec:
    """Definition of one simulated tag and its data-generation parameters."""

    name: str
    unit: str
    kind: Literal["float", "int"]
    baseline: float
    amplitude: float
    frequency_hz: float
    phase_rad: float = 0.0
    drift_per_s: float = 0.0
    noise_scale: float = 0.0
    min_value: float | None = None
    max_value: float | None = None
    fault_kind: str | None = None
    fault_gain: float = 1.0
    fault_offset: float = 0.0


@dataclass(frozen=True, slots=True)
class MachineSpec:
    """A machine: its name, tags and the fault recipe that can strike it."""

    name: str
    tags: tuple[TagSpec, ...]
    faults: tuple[FaultEvent, ...] = ()


def _fault_window(t: float, fault: FaultEvent) -> float:
    """Return the fault envelope in ``[0, 1]`` at simulation time ``t``.

    A triangular ramp avoids step discontinuities: 15 % rise, full strength in
    the middle, 15 % decay. Returns 0.0 outside the fault interval.
    """
    if t < fault.start_s or t >= fault.start_s + fault.duration_s:
        return 0.0
    pos = (t - fault.start_s) / fault.duration_s
    if pos < 0.15:
        return pos / 0.15
    if pos > 0.85:
        return (1.0 - pos) / 0.15
    return 1.0


def compute_tag_value(
    machine: MachineSpec,
    tag: TagSpec,
    t: float,
    seed: int = DEFAULT_SEED,
) -> float | int:
    """Compute the deterministic value of ``tag`` at simulation time ``t``.

    The value is a pure function of ``(machine, tag, t, seed)`` — no hidden
    state — so any caller (the server writer task, unit tests, CI) observes
    identical values for identical inputs.
    """
    base = (
        tag.baseline
        + tag.amplitude * math.sin(2.0 * math.pi * (tag.frequency_hz * t + tag.phase_rad))
        + tag.drift_per_s * t
    )

    rng = random.Random(f"{seed}|{machine.name}|{tag.name}|{t:.3f}")
    if tag.noise_scale > 0:
        base += rng.gauss(0.0, tag.noise_scale)

    window = 0.0
    if tag.fault_kind is not None:
        for fault in machine.faults:
            if fault.kind == tag.fault_kind:
                window = max(_fault_window(t, fault), window)

    value = base * (1.0 + (tag.fault_gain - 1.0) * window) + tag.fault_offset * window

    if tag.min_value is not None:
        value = max(value, tag.min_value)
    if tag.max_value is not None:
        value = min(value, tag.max_value)
    if tag.kind == "int":
        return int(value)
    return float(value)


# --------------------------------------------------------------------------- #
# Default machine park (three machines, eleven tags total)
# --------------------------------------------------------------------------- #

MOTOR_SPEC = MachineSpec(
    name="motor",
    tags=(
        TagSpec(
            name="vibracion_Hz",
            unit="Hz",
            kind="float",
            baseline=2.8,
            amplitude=0.6,
            frequency_hz=0.05,
            drift_per_s=0.0005,
            noise_scale=0.08,
            min_value=0.0,
            max_value=20.0,
            fault_kind="bearing_fault",
            fault_gain=3.0,
            fault_offset=1.5,
        ),
        TagSpec(
            name="temp_C",
            unit="°C",
            kind="float",
            baseline=62.0,
            amplitude=3.0,
            frequency_hz=0.02,
            drift_per_s=0.004,
            noise_scale=0.4,
            min_value=0.0,
            max_value=120.0,
            fault_kind="thermal_runaway",
            fault_offset=14.0,
        ),
        TagSpec(
            name="rpm",
            unit="rpm",
            kind="float",
            baseline=1480.0,
            amplitude=12.0,
            frequency_hz=0.1,
            drift_per_s=-0.02,
            noise_scale=3.0,
            min_value=0.0,
            max_value=1600.0,
            fault_kind="bearing_fault",
            fault_gain=0.92,
            fault_offset=-60.0,
        ),
        TagSpec(
            name="corriente_A",
            unit="A",
            kind="float",
            baseline=18.5,
            amplitude=1.2,
            frequency_hz=0.08,
            drift_per_s=0.002,
            noise_scale=0.25,
            min_value=0.0,
            max_value=40.0,
            fault_kind="thermal_runaway",
            fault_gain=1.08,
            fault_offset=1.2,
        ),
    ),
    faults=(
        FaultEvent(start_s=120.0, duration_s=45.0, kind="bearing_fault"),
        FaultEvent(start_s=150.0, duration_s=60.0, kind="thermal_runaway"),
    ),
)

BOMBA_SPEC = MachineSpec(
    name="bomba",
    tags=(
        TagSpec(
            name="presion_bar",
            unit="bar",
            kind="float",
            baseline=4.2,
            amplitude=0.35,
            frequency_hz=0.06,
            drift_per_s=0.0008,
            noise_scale=0.05,
            min_value=0.0,
            max_value=8.0,
            fault_kind="cavitation",
            fault_gain=0.65,
            fault_offset=-0.2,
        ),
        TagSpec(
            name="caudal_m3h",
            unit="m3/h",
            kind="float",
            baseline=96.0,
            amplitude=4.0,
            frequency_hz=0.07,
            drift_per_s=-0.01,
            noise_scale=1.2,
            min_value=0.0,
            max_value=160.0,
            fault_kind="cavitation",
            fault_gain=0.8,
            fault_offset=-20.0,
        ),
        TagSpec(
            name="temp_C",
            unit="°C",
            kind="float",
            baseline=45.0,
            amplitude=2.0,
            frequency_hz=0.02,
            drift_per_s=0.002,
            noise_scale=0.3,
            min_value=0.0,
            max_value=100.0,
            fault_kind="cavitation",
            fault_offset=6.0,
        ),
    ),
    faults=(FaultEvent(start_s=240.0, duration_s=45.0, kind="cavitation"),),
)

CINTA_SPEC = MachineSpec(
    name="cinta",
    tags=(
        TagSpec(
            name="velocidad_mps",
            unit="m/s",
            kind="float",
            baseline=1.6,
            amplitude=0.08,
            frequency_hz=0.04,
            drift_per_s=-0.0005,
            noise_scale=0.02,
            min_value=0.0,
            max_value=3.0,
            fault_kind="tension_spike",
            fault_gain=0.55,
            fault_offset=-0.1,
        ),
        TagSpec(
            name="tension_N",
            unit="N",
            kind="float",
            baseline=850.0,
            amplitude=60.0,
            frequency_hz=0.05,
            drift_per_s=0.5,
            noise_scale=8.0,
            min_value=0.0,
            max_value=2000.0,
            fault_kind="tension_spike",
            fault_gain=1.2,
            fault_offset=650.0,
        ),
        TagSpec(
            name="horas_operacion",
            unit="h",
            kind="int",
            baseline=10_000.0,
            amplitude=0.0,
            frequency_hz=0.0,
            drift_per_s=1.0 / 60.0,  # +1 operating hour per simulated minute
            noise_scale=0.0,
            min_value=10_000.0,
            max_value=9_999_999.0,
        ),
    ),
    faults=(FaultEvent(start_s=360.0, duration_s=30.0, kind="tension_spike"),),
)

DEFAULT_SPECS: tuple[MachineSpec, ...] = (MOTOR_SPEC, BOMBA_SPEC, CINTA_SPEC)

_VARIANT_TYPES: dict[str, ua.VariantType] = {
    "float": ua.VariantType.Float,  # S7 REAL
    "int": ua.VariantType.Int32,
}


def tag_node_ids(specs: Sequence[MachineSpec], ns: int = 2) -> dict[str, str]:
    """Map ``"<machine>.<tag>"`` browse names to ``ns=<ns>;s=<node>`` strings.

    These identifiers are identical in shape to the NodeIds a real S7-1500
    exposes for its data blocks, so client code does not care whether it is
    talking to the simulator or to the physical controller.
    """
    return {
        f"{machine.name}.{tag.name}": f"ns={ns};s={machine.name}.{tag.name}"
        for machine in specs
        for tag in machine.tags
    }


class PlcSimulator:
    """A deterministic OPC UA server simulating the default machine park."""

    def __init__(
        self,
        endpoint: str = DEFAULT_ENDPOINT,
        *,
        seed: int = DEFAULT_SEED,
        poll_interval: float = 0.05,
        time_scale: float = 1.0,
        specs: Sequence[MachineSpec] = DEFAULT_SPECS,
        namespace_uri: str = NAMESPACE_URI,
    ) -> None:
        self.endpoint = endpoint
        self.seed = seed
        self.poll_interval = poll_interval
        self.time_scale = time_scale
        self.specs = tuple(specs)
        self.namespace_uri = namespace_uri

        self._server: Server | None = None
        self._namespace_idx: int = 2
        self._nodes: dict[str, tuple[MachineSpec, TagSpec]] = {}
        self._sim_time: float = 0.0
        self._writer_task: asyncio.Task[None] | None = None

    # -- lifecycle --------------------------------------------------------- #

    async def start(self) -> None:
        """Initialise the server, publish all tag nodes, start the writer."""
        server = Server()
        self._server = server
        await server.init()
        server.set_endpoint(self.endpoint)
        server.set_server_name("PLC AI Simulator (deterministic)")
        # Unencrypted transport, like a factory-default S7-1500 OPC UA server.
        server.set_security_policy([ua.SecurityPolicyType.NoSecurity])

        self._namespace_idx = await server.register_namespace(self.namespace_uri)

        objects = server.nodes.objects
        self._nodes = {}
        for machine in self.specs:
            for tag in machine.tags:
                node_id = ua.NodeId(f"{machine.name}.{tag.name}", self._namespace_idx)
                initial = compute_tag_value(machine, tag, 0.0, self.seed)
                variant = ua.Variant(initial, _VARIANT_TYPES[tag.kind])
                node = await objects.add_variable(
                    nodeid=node_id,
                    bname=f"{machine.name}.{tag.name}",
                    val=variant,
                )
                # Engineering unit lives in the Description attribute, exactly
                # where a monitoring client would look on a real PLC.
                await node.write_attribute(
                    ua.AttributeIds.Description,
                    ua.DataValue(
                        ua.Variant(ua.LocalizedText(tag.unit), ua.VariantType.LocalizedText)
                    ),
                )
                self._nodes[f"{machine.name}.{tag.name}"] = (machine, tag)

        # asyncua 2.x: init() only sets the address space up; start() binds
        # the TCP listener. Then the deterministic writer takes over.
        await server.start()
        self._writer_task = asyncio.create_task(self._run_writer(), name="plc-sim-writer")
        await asyncio.sleep(0)  # let the writer publish the first tick promptly

    async def stop(self) -> None:
        """Cancel the writer and shut the OPC UA server down."""
        if self._writer_task is not None:
            self._writer_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._writer_task
            self._writer_task = None
        if self._server is not None:
            await self._server.stop()
            self._server = None

    async def __aenter__(self) -> PlcSimulator:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    # -- public accessors --------------------------------------------------- #

    @property
    def namespace_idx(self) -> int:
        """Namespace index of the simulator (2 for the default setup)."""
        return self._namespace_idx

    @property
    def sim_time(self) -> float:
        """Current simulation time in seconds (scaled by ``time_scale``)."""
        return self._sim_time

    def tag_names(self) -> list[str]:
        """All ``<machine>.<tag>`` browse names published by the server."""
        return list(self._nodes)

    def node_id(self, tag: str) -> str:
        """OPC UA node identifier (``ns=Ns;s=...``) for a ``<machine>.<tag>``."""
        return f"ns={self._namespace_idx};s={tag}"

    # -- internals ---------------------------------------------------------- #

    async def _run_writer(self) -> None:
        """Publish fresh deterministic values for every tag each poll tick."""
        while True:
            tick = self._sim_time
            for tag_name, (machine, tag) in self._nodes.items():
                value = compute_tag_value(machine, tag, tick, self.seed)
                node = self._server.get_node(  # type: ignore[union-attr]
                    ua.NodeId(tag_name, self._namespace_idx)
                )
                # Always publish with the node's declared variant type
                # (Float32 for REAL, Int32 for DINT) or the server refuses.
                await node.write_value(ua.Variant(value, _VARIANT_TYPES[tag.kind]))
            self._sim_time += self.poll_interval * self.time_scale
            await asyncio.sleep(self.poll_interval)


class BackgroundSimulator:
    """Run a :class:`PlcSimulator` in a dedicated thread + event loop.

    Lets an async client (tests, the demo script, the future MCP server) talk
    to the simulator over a real TCP socket from its own loop — the same shape
    a deployment against a physical PLC would have.
    """

    def __init__(self, simulator: PlcSimulator) -> None:
        self.simulator = simulator
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Launch the background loop and wait until the server is listening."""
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run_loop, args=(self._loop,), name="plc-sim-thread", daemon=True
        )
        self._thread.start()

        start_future = asyncio.run_coroutine_threadsafe(self.simulator.start(), self._loop)
        start_future.result(timeout=10.0)

    def stop(self) -> None:
        """Stop the simulator, the loop and join the thread (idempotent)."""
        if self._loop is None or self._thread is None:
            return
        stop_future = asyncio.run_coroutine_threadsafe(self.simulator.stop(), self._loop)
        with suppress(Exception):  # pragma: no cover - defensive shutdown
            stop_future.result(timeout=10.0)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5.0)
        self._loop = None
        self._thread = None

    @staticmethod
    def _run_loop(loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        loop.run_forever()
        # Drain pending callbacks so cancelled coroutines finish cleanly.
        loop.run_until_complete(loop.shutdown_asyncgens())  # type: ignore[arg-type]
