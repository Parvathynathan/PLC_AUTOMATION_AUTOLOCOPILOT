"""Shared pytest fixtures for the plc-ai-agent test suite.

The simulator runs in a **background thread with its own asyncio loop**
(``BackgroundSimulator``), while the client under test runs in the pytest
event loop - a real TCP conversation over ``127.0.0.1``, the same shape a
deployment against a physical PLC would have.
"""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import AsyncIterator

import pytest

from plc_ai.opcua_client import OpcUaClient
from plc_ai.opcua_simulator import BackgroundSimulator, PlcSimulator

# asyncua logs "no signing policy / password in plaintext" informational
# warnings on every unencrypted localhost connection. Our simulator is
# intentionally "factory-default PLC" (NoSecurity) and the client is
# read-only, so those per-connection notices are noise in test output.
logging.getLogger("asyncua").setLevel(logging.ERROR)


def _free_port() -> int:
    """Ask the OS for a free TCP port (closed immediately; tiny race, fine)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _endpoint(port: int) -> str:
    return f"opc.tcp://127.0.0.1:{port}"


class _RunningServer:
    """Holder so fixtures expose both the endpoint and the simulator."""

    def __init__(self, endpoint: str, simulator: PlcSimulator, background: BackgroundSimulator):
        self.endpoint = endpoint
        self.simulator = simulator
        self.background = background


@pytest.fixture
def running_server() -> AsyncIterator[_RunningServer]:
    """A default simulator (seed=42, 1x speed) reachable at a free port."""
    endpoint = _endpoint(_free_port())
    simulator = PlcSimulator(endpoint=endpoint)
    background = BackgroundSimulator(simulator)
    background.start()
    try:
        yield _RunningServer(endpoint, simulator, background)
    finally:
        background.stop()


@pytest.fixture
def fast_fault_server() -> AsyncIterator[_RunningServer]:
    """A simulator at 100x speed so injected faults play out in <2 s.

    The default ``motor`` bearing fault (120-165 simulated-seconds) and the
    thermal runaway (150-210 s) therefore occur within the first two wall
    seconds, letting integration tests observe them over real OPC UA.
    """
    endpoint = _endpoint(_free_port())
    simulator = PlcSimulator(endpoint=endpoint, time_scale=100.0)
    background = BackgroundSimulator(simulator)
    background.start()
    try:
        yield _RunningServer(endpoint, simulator, background)
    finally:
        background.stop()


async def wait_until_readable(endpoint: str, tag: str, timeout_s: float = 5.0) -> None:
    """Poll ``tag`` until the server answers, so tests never race the bind."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    last_error: Exception | None = None
    while loop.time() < deadline:
        try:
            async with OpcUaClient(endpoint=endpoint, read_timeout_s=0.5) as client:
                await client.read_tags([tag])
            return
        except Exception as exc:  # noqa: BLE001 - probing, any error is retried
            last_error = exc
            await asyncio.sleep(0.1)
    if last_error is not None:
        raise last_error
