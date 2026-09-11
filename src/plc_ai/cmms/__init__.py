"""CMMS / work-order integration (Phase 5).

Work orders follow a CMMS / SAP-PM-style shape and are persisted as JSON
documents under ``OT_DIR`` (default ``./data/work_orders``). Creating an
order **never writes to the PLC** — it only records a maintenance intent for
the human planner to review.

Phase 5 adds full order lifecycle (list, close, export CSV) and a CLI
frontend (``scripts/cli.py``).

Functions:

- ``create_work_order`` — persist a new work order (raises on invalid input;
  used by the MCP ``crear_orden_trabajo`` tool).
- ``listar_ordenes`` — list stored orders, optionally filtered by state.
- ``cerrar_orden`` — close an open work order with a result and observations.
- ``exportar_cmms`` — export all orders to a SAP-PM-style CSV.
- ``prioridad_valida`` — check whether a priority string is recognised.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path

__all__ = [
    "VALID_MAQUINAS",
    "VALID_PRIORIDADES",
    "create_work_order",
    "listar_ordenes",
    "cerrar_orden",
    "exportar_cmms",
    "load_work_order",
    "prioridad_valida",
]

log = logging.getLogger(__name__)

#: Machines the simulator park knows about (a real CMMS would validate
#: against its equipment master).
VALID_MAQUINAS: tuple[str, ...] = ("motor", "bomba", "cinta")

#: Priority ladder, lowest to highest (SAP PM style).
VALID_PRIORIDADES: tuple[str, ...] = ("baja", "media", "alta", "critica")


def prioridad_valida(prioridad: str) -> bool:
    """Return ``True`` if *prioridad* is a recognised priority level."""
    return prioridad.strip().lower() in VALID_PRIORIDADES


def _validate_maquina(maquina: str) -> str:
    """Normalise and validate a machine name. Warns on unknown machines."""
    maquina = maquina.strip().lower()
    if maquina not in VALID_MAQUINAS:
        log.warning(
            "Maquina desconocida: %r (conocidas: %s). Se permite pero "
            "considere verificar el nombre.",
            maquina,
            ", ".join(VALID_MAQUINAS),
        )
    return maquina


# --------------------------------------------------------------------------- #
# create (existing, backward-compatible: raises on invalid input)
# --------------------------------------------------------------------------- #
def create_work_order(
    *,
    maquina: str,
    prioridad: str,
    descripcion: str,
    accion: str,
    ot_dir: str | Path,
) -> dict[str, str]:
    """Persist a new work order as CMMS/SAP-PM-shaped JSON.

    Args:
        maquina: affected machine (see :data:`VALID_MAQUINAS`).
        prioridad: one of :data:`VALID_PRIORIDADES`.
        descripcion: what the operator observed.
        accion: the corrective action requested.
        ot_dir: directory where ``ot_<id>.json`` documents are stored.

    Returns:
        The stored record (``id_ot``, ``estado``, ...).

    Raises:
        ValueError: for invalid ``maquina``/``prioridad`` or empty free text.
    """
    maquina = maquina.strip().lower()
    prioridad = prioridad.strip().lower()
    descripcion = descripcion.strip()
    accion = accion.strip()

    if maquina not in VALID_MAQUINAS:
        raise ValueError(f"unknown maquina {maquina!r}; expected one of {VALID_MAQUINAS}")
    if prioridad not in VALID_PRIORIDADES:
        raise ValueError(f"unknown prioridad {prioridad!r}; expected one of {VALID_PRIORIDADES}")
    if not descripcion:
        raise ValueError("descripcion is required")
    if not accion:
        raise ValueError("accion is required")

    record = {
        "id_ot": uuid.uuid4().hex[:8],
        "maquina": maquina,
        "prioridad": prioridad,
        "descripcion": descripcion,
        "accion": accion,
        "estado": "abierta",
        "creada_en": datetime.now(UTC).isoformat(),
    }

    out_dir = Path(ot_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"ot_{record['id_ot']}.json"
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return record


# --------------------------------------------------------------------------- #
# load / list / close (Phase 5)
# --------------------------------------------------------------------------- #
def load_work_order(id_ot: str, ot_dir: str | Path) -> dict[str, str] | None:
    """Load a stored work order by id (``None`` if it does not exist)."""
    path = Path(ot_dir) / f"ot_{id_ot}.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def listar_ordenes(
    ot_dir: str | Path,
    *,
    estado: str | None = None,
) -> list[dict[str, str]]:
    """List stored work orders, optionally filtered by *estado*.

    Args:
        ot_dir: directory containing ``ot_*.json`` files.
        estado: if given, only return orders with this state (e.g. ``"abierta"``).

    Returns:
        A list of order records sorted by ``creada_en`` (oldest first), with ``id_ot`` as a deterministic tie-break
    for orders created within the same microsecond.
    """
    ot_path = Path(ot_dir)
    if not ot_path.is_dir():
        return []
    orders: list[dict[str, str]] = []
    for path in sorted(ot_path.glob("ot_*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("Skipping corrupted work order %s: %s", path.name, exc)
            continue
        if estado is not None and record.get("estado") != estado:
            continue
        orders.append(record)
    orders.sort(key=lambda order: (order.get("creada_en", ""), order.get("id_ot", "")))
    return orders


def cerrar_orden(
    id_ot: str,
    ot_dir: str | Path,
    *,
    resultado: str,
    observaciones: str = "",
) -> dict[str, str]:
    """Close an open work order with a result and optional observations.

    The order must exist and be in ``"abierta"`` state; otherwise the
    function returns an error dict instead of raising (defensive design).

    Args:
        id_ot: the 8-char order id.
        ot_dir: directory containing ``ot_*.json`` files.
        resultado: short description of what was done (e.g. ``"reparado"``).
        observaciones: free-text notes (optional).

    Returns:
        The updated record on success, or ``{"error": "<reason>"}`` on failure.
    """
    record = load_work_order(id_ot, ot_dir)
    if record is None:
        return {"error": f"orden {id_ot!r} not found"}
    if record.get("estado") != "abierta":
        return {"error": f"orden {id_ot!r} is already in state {record['estado']!r}"}
    record["estado"] = "cerrada"
    record["resultado"] = resultado.strip()
    record["observaciones"] = observaciones.strip()
    record["cerrada_en"] = datetime.now(UTC).isoformat()
    path = Path(ot_dir) / f"ot_{id_ot}.json"
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return record


# --------------------------------------------------------------------------- #
# CSV export (SAP-PM style)
# --------------------------------------------------------------------------- #
_CSV_FIELDS = ("id_ot", "maquina", "prioridad", "estado", "creada_en", "cerrada_en", "resultado")


def exportar_cmms(ot_dir: str | Path, path: str | Path) -> str:
    """Export all work orders to a CSV file (SAP-PM-style columns).

    Columns: ``id_ot, maquina, prioridad, estado, creada_en, cerrada_en,
    resultado``. Open orders have empty ``cerrada_en`` and ``resultado``.

    Args:
        ot_dir: directory containing ``ot_*.json`` files.
        path: destination CSV path.

    Returns:
        The CSV content as a string (also written to *path*).
    """
    orders = listar_ordenes(ot_dir)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=_CSV_FIELDS, extrasaction="ignore")
    writer.writeheader()
    for order in orders:
        writer.writerow(order)
    csv_text = buf.getvalue()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(csv_text, encoding="utf-8")
    return csv_text
