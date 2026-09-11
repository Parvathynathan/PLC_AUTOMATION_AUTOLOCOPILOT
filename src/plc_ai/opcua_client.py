"""OPC UA client for reading PLC tags (Phase 1).

A read-only client built on ``asyncua`` that works against **both**:

- the bundled simulator (:mod:`plc_ai.opcua_simulator`), and
- a real Siemens S7-1500 (native OPC UA server, port 4840): the NodeId
  scheme and the unit lookup stay identical, so the agent layer cannot tell
  them apart.

Design notes:

- **Read-only by design.** ``read_tags`` only reads; writes are gated behind
  an explicit, human-reviewed capability that lands with Phase 4.
- Timeouts are aggressive (2 s connect, 1 s per tag read) so a stalled PLC or
  network never hangs the agent; on timeout a :class:`TagReadError` is raised
  with the offending tag name.
- Each reading exposes ``quality`` as ``0 = bad`` / ``1 = good``, derived from
  the OPC UA StatusCode severity bits (``00`` = Good). Uncertain counts as bad
  (conservative; see docs/DECISIONS.md ADR-003).
- The engineering unit is read from the *Description* attribute of the tag
  node - exactly where the simulator publishes it and where a real tag table
  would carry it. If absent (some PLCs), the unit falls back to ``""``.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from asyncua import Client, ua

__all__ = [
    "OpcUaClient",
    "OpcUaClientError",
    "OpcUaConnectionError",
    "TagReadError",
    "TagReading",
]

DEFAULT_ENDPOINT = "opc.tcp://127.0.0.1:4840"
DEFAULT_NS = 2
DEFAULT_CONNECT_TIMEOUT_S = 2.0
DEFAULT_READ_TIMEOUT_S = 1.0

# OPC UA StatusCode severity lives in the TOP two bits (30-31):
# 00=Good, 01=Uncertain, 10/11=Bad.
_STATUS_SEVERITY_MASK = 0xC0000000


class OpcUaClientError(Exception):
    """Base error for all client failures."""


class OpcUaConnectionError(OpcUaClientError):
    """Could not reach the OPC UA server within the connect timeout."""


class TagReadError(OpcUaClientError):
    """A tag could not be read (unknown tag, timeout, or server error)."""


@dataclass(frozen=True, slots=True)
class TagReading:
    """One tag value read from the OPC UA server, with its quality context."""

    name: str
    """``<machine>.<tag>`` name as requested."""
    value: float | int
    """Current value of the tag."""
    unit: str
    """Engineering unit from the Description attribute (``""`` if not exposed)."""
    timestamp: datetime
    """Source timestamp reported by the server (UTC)."""
    quality: int
    """``1`` = good, ``0`` = bad/uncertain (see ADR-003)."""

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly representation (UTC timestamp as ISO-8601)."""
        return {
            "name": self.name,
            "value": self.value,
            "unit": self.unit,
            "timestamp": self.timestamp.isoformat(),
            "quality": self.quality,
        }


def _read_timeout_from_env() -> float:
    try:
        return float(os.getenv("OPCUA_READ_TIMEOUT_S", str(DEFAULT_READ_TIMEOUT_S)))
    except ValueError:
        return DEFAULT_READ_TIMEOUT_S


def status_is_good(status_code: int) -> bool:
    """Map an OPC UA StatusCode to the binary quality contract.

    Returns ``True`` for Good and ``False`` for Uncertain/Bad (conservative).
    """
    return (status_code & _STATUS_SEVERITY_MASK) == 0


class OpcUaClient:
    """Async, read-only OPC UA client with short timeouts.

    Constructor precedence for endpoint/namespace:
    explicit argument > ``OPCUA_ENDPOINT`` / ``OPCUA_NS`` env vars > defaults.
    """

    def __init__(
        self,
        endpoint: str | None = None,
        *,
        ns: int | None = None,
        connect_timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S,
        read_timeout_s: float | None = None,
        username: str | None = None,
        password: str | None = None,
    ) -> None:
        self.endpoint = endpoint or os.getenv("OPCUA_ENDPOINT", DEFAULT_ENDPOINT)
        self.ns = ns if ns is not None else int(os.getenv("OPCUA_NS", str(DEFAULT_NS)))
        self.connect_timeout_s = connect_timeout_s
        self.read_timeout_s = (
            read_timeout_s if read_timeout_s is not None else _read_timeout_from_env()
        )
        self.username = username
        self.password = password

        self._client: Client | None = None
        self._unit_cache: dict[str, str] = {}

    # -- lifecycle --------------------------------------------------------- #

    async def connect(self) -> None:
        """Connect to the server, failing fast (default 2 s) if unreachable."""
        client = Client(self.endpoint, timeout=self.connect_timeout_s)
        if self.username is not None:
            client.set_user(self.username, self.password or "")

        try:
            await asyncio.wait_for(client.connect(), timeout=self.connect_timeout_s)
        except (TimeoutError, OSError, ua.UaStatusCodeError) as exc:
            raise OpcUaConnectionError(
                f"could not connect to {self.endpoint} within {self.connect_timeout_s}s: {exc}"
            ) from exc
        self._client = client
        self._unit_cache = {}

    async def disconnect(self) -> None:
        """Close the session, releasing the transport (idempotent)."""
        if self._client is None:
            return
        try:
            await self._client.disconnect()
        finally:
            self._client = None

    async def __aenter__(self) -> OpcUaClient:
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.disconnect()

    # -- reading ----------------------------------------------------------- #

    async def read_tags(self, tags: Sequence[str]) -> list[TagReading]:
        """Read one or more tags sequentially.

        Args:
            tags: ``"<machine>.<tag>"`` browse names (e.g. ``"motor.temp_C"``).

        Returns:
            One :class:`TagReading` per tag, in request order.

        Raises:
            OpcUaConnectionError: if the client is not connected.
            TagReadError: if a tag cannot be read (unknown, timeout, ...).
        """
        if self._client is None:
            raise OpcUaConnectionError("client not connected - call connect() first")

        readings: list[TagReading] = []
        for tag in tags:
            readings.append(await self._read_one(tag))
        return readings

    # Alias kept from the original project spec; prefer ``read_tags``.
    leer_tags = read_tags

    async def _read_one(self, tag: str) -> TagReading:
        if self._client is None:  # pragma: no cover - guarded by read_tags()
            raise OpcUaConnectionError("client not connected")
        node = self._client.get_node(ua.NodeId(tag, self.ns))

        try:
            data_value = await asyncio.wait_for(node.read_data_value(), timeout=self.read_timeout_s)
        except (TimeoutError, ua.UaStatusCodeError, OSError) as exc:
            raise TagReadError(
                f"failed to read tag {tag!r} within {self.read_timeout_s}s: {exc}"
            ) from exc

        return TagReading(
            name=tag,
            value=_python_value(data_value),
            unit=await self._unit_for(node, tag),
            timestamp=data_value.SourceTimestamp or datetime.now(UTC),
            quality=1 if data_value.StatusCode.is_good() else 0,
        )

    async def _unit_for(self, node: ua.Node, tag: str) -> str:
        """Cached lookup of the tag's unit (the node Description attribute)."""
        cached = self._unit_cache.get(tag)
        if cached is not None:
            return cached
        unit = ""
        try:
            dv = await asyncio.wait_for(
                node.read_attribute(ua.AttributeIds.Description),
                timeout=self.read_timeout_s,
            )
            raw = _python_value(dv)
            if hasattr(raw, "Text"):
                unit = raw.Text  # ua.LocalizedText
            elif raw is not None:
                unit = str(raw)
        except (TimeoutError, ua.UaStatusCodeError, OSError):
            unit = ""  # real PLCs may not carry descriptions - never fatal
        self._unit_cache[tag] = unit
        return unit


def _python_value(data_value: ua.DataValue) -> Any:
    """Unwrap a DataValue to its plain Python value, tolerating Variant boxing."""
    value = data_value.Value
    if isinstance(value, ua.Variant):
        return value.Value
    return value
