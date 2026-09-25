#!/usr/bin/env python3
"""Evaluate deterministic SCL alarm blocks against golden control semantics.

Run this inside the project environment created by ``pip install -r requirements.txt``.
It calls the package generator and structural validator directly and performs no
network, LLM, compiler, OPC UA server, or real-PLC access. Each case asserts
validated parameter-header text and semantic fragments in generated SCL source.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from plc_ai.scl.generator import generate_scl  # noqa: E402
from plc_ai.scl.validator import validate_scl  # noqa: E402


@dataclass(frozen=True, slots=True)
class AlarmCase:
    """A named SCL template and its control-engineering semantic assertions."""

    name: str
    template: str
    params: dict[str, float]
    expected_fragments: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CaseResult:
    """The deterministic outcome of one golden case."""

    name: str
    template: str
    passed: bool
    failures: tuple[str, ...]


GOLDEN_CASES: tuple[AlarmCase, ...] = (
    AlarmCase(
        name="thermal-high-trip-latches",
        template="proteccion_termica",
        params={"limite": 85.0, "histeresis": 3.0},
        expected_fragments=(
            "FUNCTION_BLOCK FB_ProteccionTermica",
            "    temp_actual : REAL;",
            "    temp_max : REAL;",
            "    alarma : BOOL;",
            "    IF temp_actual > temp_max THEN",
            "        alarma_interna := TRUE;",
            "    IF alarma_interna THEN",
            "        alarma := TRUE;",
        ),
    ),
    AlarmCase(
        name="thermal-hysteresis-release",
        template="proteccion_termica",
        params={"limite": 85.0, "histeresis": 3.0},
        expected_fragments=(
            "    temp_hyst : REAL;",
            "    ELSIF temp_actual < (temp_max - temp_hyst) THEN",
            "        alarma_interna := FALSE;",
            "    IF hist_reset THEN",
            "        alarma := FALSE;",
        ),
    ),
    AlarmCase(
        name="motor-start-stop-interlock-and-fault",
        template="control_arranque_parada",
        params={},
        expected_fragments=(
            "FUNCTION_BLOCK FB_ControlArranqueParada",
            "    btn_start : BOOL;",
            "    btn_stop : BOOL;",
            "    sello_interlock : BOOL;",
            "    IF NOT btn_stop OR proteccion_termica OR NOT sello_interlock THEN",
            "        sello := FALSE;",
            "    ELSIF btn_start AND NOT feedback_running THEN",
            "        sello := TRUE;",
            "    salida_contactor := sello;",
            "    fallo_arranque := sello AND NOT feedback_running;",
        ),
    ),
    AlarmCase(
        name="operating-hours-reset-and-increment",
        template="acumulador_horas",
        params={},
        expected_fragments=(
            "FUNCTION_BLOCK FB_AcumuladorHoras",
            "    motor_running : BOOL;",
            "    reset_horas : BOOL;",
            "    horas_operacion : DINT;",
            "    IF reset_horas THEN",
            "        horas_operacion := 0;",
            "        tick_ms := T#0ms;",
            "        tick_ms := tick_ms + T#100ms;",
            "        IF tick_ms >= T#1h THEN",
            "            horas_operacion := horas_operacion + 1;",
            "            tick_ms := tick_ms - T#1h;",
        ),
    ),
    AlarmCase(
        name="pressure-high-trip",
        template="supervision_presion",
        params={"presion_alta": 6.5, "presion_baja": 2.0},
        expected_fragments=(
            "FUNCTION_BLOCK FB_SupervisionPresion",
            "    presion_actual : REAL;",
            "    presion_alta : REAL;",
            "    alarma_alta : BOOL;",
            "    IF presion_actual > presion_alta THEN",
            "        alta_interna := TRUE;",
            "    IF alta_interna THEN",
            "        alarma_alta := TRUE;",
        ),
    ),
    AlarmCase(
        name="pressure-low-trip",
        template="supervision_presion",
        params={"presion_alta": 6.5, "presion_baja": 2.0},
        expected_fragments=(
            "    presion_baja : REAL;",
            "    alarma_baja : BOOL;",
            "    IF presion_actual < presion_baja THEN",
            "        baja_interna := TRUE;",
            "    IF baja_interna THEN",
            "        alarma_baja := TRUE;",
            "    IF reset_alarmas THEN",
        ),
    ),
    AlarmCase(
        name="current-overcurrent-return-threshold",
        template="supervision_corriente",
        params={"corriente_max": 32.0, "corriente_retorno": 26.0},
        expected_fragments=(
            "FUNCTION_BLOCK FB_SupervisionCorriente",
            "    corriente_max : REAL;",
            "    corriente_retorno : REAL;",
            "    proteccion_activa : BOOL;",
            "    IF corriente_actual > corriente_max THEN",
            "        trip_interna := TRUE;",
            "    ELSIF corriente_actual < corriente_retorno THEN",
            "        trip_interna := FALSE;",
            "    proteccion_activa := proteccion_activa OR trip_interna;",
            "    alarma_sobrecorriente := proteccion_activa;",
        ),
    ),
    AlarmCase(
        name="tank-level-control-band",
        template="control_nivel_tanque",
        params={"nivel_alto": 90.0, "nivel_bajo": 15.0, "nivel_medio": 45.0},
        expected_fragments=(
            "FUNCTION_BLOCK FB_ControlNivelTanque",
            "    nivel_actual : REAL;",
            "    nivel_alto : REAL;",
            "    nivel_bajo : REAL;",
            "    nivel_medio : REAL;",
            "    bomba_llenado : BOOL;",
            "    IF nivel_actual < nivel_medio OR arranque_manual THEN",
            "        sello_bomba := TRUE;",
            "    ELSIF nivel_actual >= nivel_alto THEN",
            "        sello_bomba := FALSE;",
            "    IF nivel_actual >= nivel_alto THEN",
            "        alarma_nivel_alto := TRUE;",
            "    IF nivel_actual <= nivel_bajo THEN",
            "        alarma_nivel_bajo := TRUE;",
        ),
    ),
    AlarmCase(
        name="vibration-trip-hysteresis-latch",
        template="supervision_vibracion",
        params={"vibracion_max": 7.0, "vibracion_histeresis": 0.5},
        expected_fragments=(
            "FUNCTION_BLOCK FB_SupervisionVibracion",
            "    vibracion_max : REAL;",
            "    vibracion_histeresis : REAL;",
            "    alarma_vibracion : BOOL;",
            "    IF vibracion_actual > vibracion_max THEN",
            "        trip_vibracion := TRUE;",
            "    ELSIF vibracion_actual < (vibracion_max - vibracion_histeresis) THEN",
            "        trip_vibracion := FALSE;",
            "    IF trip_vibracion THEN",
            "        alarma_vibracion := TRUE;",
        ),
    ),
    AlarmCase(
        name="speed-band-trip-and-rearm",
        template="supervision_velocidad",
        params={"velocidad_alta": 1500.0, "velocidad_baja": 1200.0},
        expected_fragments=(
            "FUNCTION_BLOCK FB_SupervisionVelocidad",
            "    velocidad_actual : REAL;",
            "    velocidad_alta : REAL;",
            "    velocidad_baja : REAL;",
            "    alarma_alta : BOOL;",
            "    alarma_baja : BOOL;",
            "    IF velocidad_actual > velocidad_alta THEN",
            "        alta_interna := TRUE;",
            "    ELSIF velocidad_actual < (velocidad_alta - 50.0) THEN",
            "        alta_interna := FALSE;",
            "    IF velocidad_actual < velocidad_baja THEN",
            "        baja_interna := TRUE;",
            "    ELSIF velocidad_actual > (velocidad_baja + 50.0) THEN",
            "        baja_interna := FALSE;",
        ),
    ),
)


def _format_parameter_header(params: dict[str, float]) -> str:
    """Format the canonical comment header expected from validated parameters."""
    values = ", ".join(
        f"{key}={int(value) if value.is_integer() else value}" for key, value in params.items()
    )
    return f"// parametros: {values}"


def evaluate_case(case: AlarmCase) -> CaseResult:
    """Generate and structurally validate one case, then check its semantics."""
    scl, _ = generate_scl(
        objetivo=f"Golden alarm evaluation: {case.name}",
        contexto=case.params,
        plantilla=case.template,
    )
    report = validate_scl(scl)
    failures: list[str] = []

    if not report.valido:
        failures.append(f"SCL validator rejected the block: {'; '.join(report.errores)}")
    if case.params:
        expected_header = _format_parameter_header(case.params)
        if expected_header not in scl:
            failures.append(f"missing validated parameter header: {expected_header!r}")
    elif "// parametros:" in scl:
        failures.append("unexpected parameter header for a parameterless template")
    for fragment in case.expected_fragments:
        if fragment not in scl:
            failures.append(f"missing expected SCL fragment: {fragment!r}")

    return CaseResult(
        name=case.name,
        template=case.template,
        passed=not failures,
        failures=tuple(failures),
    )


def evaluate_cases() -> tuple[CaseResult, ...]:
    """Run every golden case in its fixed declaration order."""
    return tuple(evaluate_case(case) for case in GOLDEN_CASES)


def main() -> int:
    """Run the evaluator and return a process exit status."""
    parser = argparse.ArgumentParser(
        description="Offline golden evaluator for deterministic PLC alarm SCL",
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = parser.parse_args()

    results = evaluate_cases()
    passed = sum(result.passed for result in results)
    total = len(results)

    if args.json:
        payload = {
            "summary": {"passed": passed, "total": total},
            "cases": [asdict(result) for result in results],
        }
        print(json.dumps(payload, indent=2))
    else:
        print(f"  {'CASE':40s} RESULT")
        print(f"  {'-' * 40} ------")
        for result in results:
            status = "PASS" if result.passed else "FAIL"
            print(f"  {result.name:40s} {status}")
            for failure in result.failures:
                print(f"      - {failure}")
        print(f"\n  {passed}/{total} PASS")

    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
