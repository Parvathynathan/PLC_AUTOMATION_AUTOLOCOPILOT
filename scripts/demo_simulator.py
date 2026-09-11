#!/usr/bin/env python3
"""Demo: start the OPC UA simulator and read five live tags as JSON.

Launch the simulator in a background thread (real TCP), connect with the
``OpcUaClient``, read a selection of tags across all three machines, and
print the result as formatted JSON.

Usage::

    python scripts/demo_simulator.py

The entire loop takes ~3 s (1 s startup, one read per tag, cleanup).
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from datetime import UTC, datetime
from pathlib import Path

# Allow running straight from a source checkout: ``python scripts/demo.py``
# puts ``scripts/`` on sys.path, so expose the ``src/`` tree explicitly.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plc_ai.opcua_client import OpcUaClient
from plc_ai.opcua_simulator import BackgroundSimulator, PlcSimulator


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


SELECTED_TAGS = [
    "motor.vibracion_Hz",
    "motor.temp_C",
    "motor.rpm",
    "bomba.presion_bar",
    "cinta.velocidad_mps",
]


async def run_demo() -> None:
    port = _free_port()
    endpoint = f"opc.tcp://127.0.0.1:{port}"
    simulator = PlcSimulator(endpoint=endpoint)
    background = BackgroundSimulator(simulator)
    background.start()

    print(f"Simulator listening on {endpoint}", file=sys.stderr)

    try:
        async with OpcUaClient(endpoint=endpoint, read_timeout_s=2.0) as client:
            readings = await client.read_tags(SELECTED_TAGS)
            output = {
                "demo": "plc-ai-agent OPC UA simulator (seed=42)",
                "endpoint": endpoint,
                "tags_read": len(readings),
                "tags": [r.as_dict() for r in readings],
                "server_time_utc": datetime.now(UTC).isoformat(),
            }
            print(json.dumps(output, indent=2, default=str))
    finally:
        background.stop()


def main() -> None:
    asyncio.run(run_demo())


if __name__ == "__main__":
    main()
