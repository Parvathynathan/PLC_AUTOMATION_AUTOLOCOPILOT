"""Tests for the CMMS / work-order module (Phase 5).

Covers: create, list, close, export CSV, machine validation (warns on
unknown), priority validation, and the JSON persistence contract.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

import pytest

from plc_ai.cmms import (
    VALID_PRIORIDADES,
    cerrar_orden,
    create_work_order,
    exportar_cmms,
    listar_ordenes,
    load_work_order,
    prioridad_valida,
)


class TestCreateWorkOrder:
    """create_work_order persists a JSON record and raises on bad input."""

    def test_creates_json_file(self, tmp_path: Path) -> None:
        record = create_work_order(
            maquina="motor",
            prioridad="alta",
            descripcion="Temperature alarm",
            accion="Check cooling",
            ot_dir=tmp_path,
        )
        assert record["estado"] == "abierta"
        assert record["maquina"] == "motor"
        path = tmp_path / f"ot_{record['id_ot']}.json"
        assert path.is_file()

    def test_id_ot_is_8_hex_chars(self, tmp_path: Path) -> None:
        record = create_work_order(
            maquina="bomba",
            prioridad="baja",
            descripcion="Routine check",
            accion="Inspect seals",
            ot_dir=tmp_path,
        )
        assert len(record["id_ot"]) == 8
        assert all(c in "0123456789abcdef" for c in record["id_ot"])

    def test_unknown_maquina_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="unknown maquina"):
            create_work_order(
                maquina="robot",
                prioridad="alta",
                descripcion="desc",
                accion="act",
                ot_dir=tmp_path,
            )

    def test_unknown_prioridad_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="unknown prioridad"):
            create_work_order(
                maquina="motor",
                prioridad="urgente",
                descripcion="desc",
                accion="act",
                ot_dir=tmp_path,
            )

    def test_empty_descripcion_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="descripcion is required"):
            create_work_order(
                maquina="motor",
                prioridad="alta",
                descripcion="",
                accion="act",
                ot_dir=tmp_path,
            )

    def test_empty_accion_raises(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="accion is required"):
            create_work_order(
                maquina="motor",
                prioridad="alta",
                descripcion="desc",
                accion="",
                ot_dir=tmp_path,
            )


class TestLoadWorkOrder:
    def test_load_existing(self, tmp_path: Path) -> None:
        created = create_work_order(
            maquina="motor",
            prioridad="media",
            descripcion="test",
            accion="fix",
            ot_dir=tmp_path,
        )
        loaded = load_work_order(created["id_ot"], tmp_path)
        assert loaded is not None
        assert loaded["id_ot"] == created["id_ot"]

    def test_load_nonexistent_returns_none(self, tmp_path: Path) -> None:
        assert load_work_order("deadbeef", tmp_path) is None


class TestListarOrdenes:
    def test_list_all(self, tmp_path: Path) -> None:
        create_work_order(
            maquina="motor",
            prioridad="alta",
            descripcion="a",
            accion="fix",
            ot_dir=tmp_path,
        )
        create_work_order(
            maquina="bomba",
            prioridad="baja",
            descripcion="b",
            accion="check",
            ot_dir=tmp_path,
        )
        orders = listar_ordenes(tmp_path)
        assert len(orders) == 2

    def test_list_filter_by_estado(self, tmp_path: Path) -> None:
        create_work_order(
            maquina="motor",
            prioridad="alta",
            descripcion="a",
            accion="fix",
            ot_dir=tmp_path,
        )
        orders = listar_ordenes(tmp_path, estado="cerrada")
        assert len(orders) == 0

    def test_list_empty_dir(self, tmp_path: Path) -> None:
        assert listar_ordenes(tmp_path / "nonexistent") == []

    def test_list_sorted_by_creada_en(self, tmp_path: Path) -> None:
        create_work_order(
            maquina="motor",
            prioridad="alta",
            descripcion="first",
            accion="a",
            ot_dir=tmp_path,
        )
        create_work_order(
            maquina="bomba",
            prioridad="media",
            descripcion="second",
            accion="b",
            ot_dir=tmp_path,
        )
        orders = listar_ordenes(tmp_path)
        assert orders[0]["descripcion"] == "first"
        assert orders[1]["descripcion"] == "second"


class TestCerrarOrden:
    def test_close_open_order(self, tmp_path: Path) -> None:
        created = create_work_order(
            maquina="motor",
            prioridad="alta",
            descripcion="desc",
            accion="act",
            ot_dir=tmp_path,
        )
        result = cerrar_orden(
            created["id_ot"],
            tmp_path,
            resultado="reparado",
            observaciones="Done at 14:00",
        )
        assert result["estado"] == "cerrada"
        assert result["resultado"] == "reparado"
        assert "cerrada_en" in result
        assert result["observaciones"] == "Done at 14:00"

    def test_close_nonexistent_returns_error(self, tmp_path: Path) -> None:
        result = cerrar_orden("deadbeef", tmp_path, resultado="done")
        assert "error" in result
        assert "not found" in result["error"]

    def test_close_already_closed_returns_error(self, tmp_path: Path) -> None:
        created = create_work_order(
            maquina="motor",
            prioridad="alta",
            descripcion="desc",
            accion="act",
            ot_dir=tmp_path,
        )
        cerrar_orden(created["id_ot"], tmp_path, resultado="first close")
        result = cerrar_orden(created["id_ot"], tmp_path, resultado="second close")
        assert "error" in result
        assert "cerrada" in result["error"]

    def test_close_updates_json_file(self, tmp_path: Path) -> None:
        created = create_work_order(
            maquina="motor",
            prioridad="alta",
            descripcion="desc",
            accion="act",
            ot_dir=tmp_path,
        )
        cerrar_orden(created["id_ot"], tmp_path, resultado="reparado")
        loaded = load_work_order(created["id_ot"], tmp_path)
        assert loaded is not None
        assert loaded["estado"] == "cerrada"
        assert loaded["resultado"] == "reparado"
        assert "cerrada_en" in loaded


class TestExportarCMMS:
    def test_export_csv(self, tmp_path: Path) -> None:
        create_work_order(
            maquina="motor",
            prioridad="alta",
            descripcion="a",
            accion="fix",
            ot_dir=tmp_path,
        )
        create_work_order(
            maquina="bomba",
            prioridad="media",
            descripcion="b",
            accion="check",
            ot_dir=tmp_path,
        )
        csv_path = tmp_path / "export.csv"
        csv_text = exportar_cmms(tmp_path, csv_path)
        assert csv_path.is_file()
        reader = csv.DictReader(io.StringIO(csv_text))
        rows = list(reader)
        assert len(rows) == 2
        assert rows[0]["maquina"] == "motor"
        assert rows[1]["maquina"] == "bomba"
        assert rows[0]["estado"] == "abierta"

    def test_export_includes_closed_orders(self, tmp_path: Path) -> None:
        created = create_work_order(
            maquina="cinta",
            prioridad="alta",
            descripcion="tension",
            accion="adjust",
            ot_dir=tmp_path,
        )
        cerrar_orden(created["id_ot"], tmp_path, resultado="reparado")
        csv_path = tmp_path / "export.csv"
        csv_text = exportar_cmms(tmp_path, csv_path)
        reader = csv.DictReader(io.StringIO(csv_text))
        rows = list(reader)
        assert len(rows) == 1
        assert rows[0]["estado"] == "cerrada"
        assert rows[0]["resultado"] == "reparado"

    def test_export_empty_dir(self, tmp_path: Path) -> None:
        csv_path = tmp_path / "export.csv"
        csv_text = exportar_cmms(tmp_path, csv_path)
        reader = csv.DictReader(io.StringIO(csv_text))
        assert list(reader) == []


class TestPrioridadValida:
    def test_valid_priorities(self) -> None:
        for p in VALID_PRIORIDADES:
            assert prioridad_valida(p) is True

    def test_invalid_priority(self) -> None:
        assert prioridad_valida("urgente") is False
        assert prioridad_valida("") is False
