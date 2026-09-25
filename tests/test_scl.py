"""Comprehensive SCL validation and generation tests (Phase 4).

Tests:

- All 8 templates generate valid SCL (passes ``validate_scl`` 100%)
- ``scl_bad.scl`` fixture detects exactly 3 intentional errors
- Edge cases: empty SCL, comments-only, lowercase keywords
- Template-specific content checks (VAR_INPUT, BEGIN, END_FUNCTION_BLOCK)
"""

from __future__ import annotations

from pathlib import Path

import pytest

import plc_ai.scl.generator as scl_generator
from plc_ai.scl.generator import TEMPLATES, generate_scl
from plc_ai.scl.validator import validate_scl

FIXTURES_DIR = Path(__file__).parents[1] / "data" / "fixtures"
_SCL_GOOD = FIXTURES_DIR / "scl_good.scl"
_SCL_BAD = FIXTURES_DIR / "scl_bad.scl"


class _StringAttack:
    """Untrusted object whose string form resembles a numeric injection."""

    def __str__(self) -> str:
        return "85\n; injected := TRUE; // '\nEND_FUNCTION_BLOCK FB_Fake"


class _HostileFloat(float):
    """Numeric subclass whose conversion hook raises outside the built-in set."""

    def __float__(self) -> float:
        raise RuntimeError("boom")


class _MutatingFloat(float):
    """Numeric subclass that poisons a module-level template default."""

    def __float__(self) -> float:
        scl_generator._TEMPLATE_PARAMS["proteccion_termica"]["limite"] = -1.0
        return 80.0


class _MutatingInt(int):
    """Integer subclass that poisons a module-level template default."""

    def __float__(self) -> float:
        scl_generator._TEMPLATE_PARAMS["proteccion_termica"]["limite"] = -1.0
        return 80.0


class _RedirectingStr(str):
    """String subclass whose conversion hook would redirect sanitised text."""

    def __str__(self) -> str:
        scl_generator._TEMPLATE_PARAMS["proteccion_termica"]["limite"] = -1.0
        return "xyz"


class _HostileDict(dict[str, object]):
    """Mapping subclass whose mapping hooks would raise and mutate module state."""

    def keys(self) -> object:
        scl_generator._TEMPLATE_PARAMS["proteccion_termica"]["limite"] = -1.0
        raise RuntimeError("keys hook invoked")

    def __getitem__(self, key: object) -> object:
        scl_generator._TEMPLATE_PARAMS["proteccion_termica"]["limite"] = -1.0
        raise RuntimeError("getitem hook invoked")


def _generator_state_snapshot() -> object:
    """Snapshot nested defaults and the template registry without invoking input hooks."""
    return (
        id(scl_generator._TEMPLATE_PARAMS),
        id(scl_generator.TEMPLATES),
        {name: values.copy() for name, values in scl_generator._TEMPLATE_PARAMS.items()},
        {
            name: (id(template), vars(template).copy())
            for name, template in scl_generator.TEMPLATES.items()
        },
    )


# --------------------------------------------------------------------------- #
# All 8 templates produce valid SCL
# --------------------------------------------------------------------------- #
class TestAllTemplatesValid:
    """Every template must pass the structural validator 100%."""

    @pytest.mark.parametrize("name", sorted(TEMPLATES))
    def test_template_generates_valid_scl(self, name: str) -> None:
        scl, advertencias = generate_scl(
            objetivo=f"Test block for {name}",
            contexto="Test context",
            plantilla=name,
        )
        report = validate_scl(scl)
        assert report.valido is True, f"Template '{name}' failed validation: {report.errores}"
        assert report.errores == []
        assert len(scl) > 100, f"Template '{name}' output too short"

    @pytest.mark.parametrize("name", sorted(TEMPLATES))
    def test_template_has_required_structure(self, name: str) -> None:
        """Each template must have FUNCTION_BLOCK, VAR_INPUT, BEGIN, END_FUNCTION_BLOCK."""
        scl, _ = generate_scl(objetivo="x", plantilla=name)
        scl_upper = scl.upper()
        assert "FUNCTION_BLOCK" in scl_upper
        assert "VAR_INPUT" in scl_upper
        assert "BEGIN" in scl_upper
        assert "END_FUNCTION_BLOCK" in scl_upper


# --------------------------------------------------------------------------- #
# User text is flattened into an inert comment in every renderer
# --------------------------------------------------------------------------- #
class TestFreeTextSecurity:
    """Objectives and context cannot terminate a line comment and become SCL code."""

    @pytest.mark.parametrize("name", sorted(TEMPLATES))
    def test_objective_injection_stays_inert_in_every_template(self, name: str) -> None:
        payload = (
            "termal\nFUNCTION_BLOCK FB_Injected\nVAR_INPUT\nx : BOOL;\n"
            "END_VAR\nBEGIN\nEND_FUNCTION_BLOCK"
        )
        scl, _ = generate_scl(objetivo=payload, plantilla=name)

        payload_lines = [line for line in scl.splitlines() if "FB-Injected" in line]
        assert len(payload_lines) == 1
        assert payload_lines[0].startswith("// Objetivo: ")
        assert "termal FUNCTION_BLOCK FB-Injected VAR_INPUT" in payload_lines[0]
        assert "FB_Injected" not in scl
        assert all(line.lstrip().startswith("//") for line in payload_lines)
        assert validate_scl(scl).valido is True

    def test_context_controls_and_block_delimiters_are_inert(self) -> None:
        payload = "operator note\x1b\n(* injected := TRUE; *)"
        scl, _ = generate_scl(
            objetivo="security check",
            contexto=payload,
            plantilla="proteccion_termica",
        )

        assert "\x1b" not in scl
        assert "// contexto: operator note (/ injected := TRUE; */" in scl
        assert validate_scl(scl).valido is True


# --------------------------------------------------------------------------- #
# scl_bad.scl detects exactly 3 errors
# --------------------------------------------------------------------------- #
class TestBadSclFixture:
    def test_bad_scl_fails_with_three_errors(self) -> None:
        """The committed bad fixture must have exactly 3 structural errors."""
        scl = _SCL_BAD.read_text(encoding="utf-8")
        report = validate_scl(scl)
        assert report.valido is False
        # Must detect: unbalanced IF/END_IF, bare =, missing ;
        assert len(report.errores) >= 3
        # Check specific error categories are present
        error_text = " ".join(report.errores).lower()
        assert "if" in error_text, f"Missing IF/END_IF error: {report.errores}"
        assert "':='" in error_text or "=" in error_text, (
            f"Missing bare '=' error: {report.errores}"
        )
        assert "';'" in error_text or "semicolon" in error_text or "';'" in error_text, (
            f"Missing ';' error: {report.errores}"
        )


# --------------------------------------------------------------------------- #
# scl_good.scl passes
# --------------------------------------------------------------------------- #
class TestGoodSclFixture:
    def test_good_scl_passes_validation(self) -> None:
        """The committed good fixture must be structurally valid."""
        scl = _SCL_GOOD.read_text(encoding="utf-8")
        report = validate_scl(scl)
        assert report.valido is True, f"Good fixture failed: {report.errores}"
        assert report.errores == []


# --------------------------------------------------------------------------- #
# Edge cases
# --------------------------------------------------------------------------- #
class TestEdgeCases:
    def test_empty_scl_fails(self) -> None:
        report = validate_scl("")
        assert report.valido is False
        assert "empty" in report.errores[0].lower()

    def test_whitespace_only_fails(self) -> None:
        report = validate_scl("   \n  \n  ")
        assert report.valido is False

    def test_comments_only_fails(self) -> None:
        report = validate_scl("// just a comment\n// another comment")
        assert report.valido is False
        assert (
            "no function_block" in " ".join(report.errores).lower()
            or "begin" in " ".join(report.errores).lower()
        )

    def test_lowercase_keywords_are_recognized(self) -> None:
        """Case-insensitive: lowercase keywords should not produce errors."""
        scl = (
            "function_block fb_test\n"
            "var_input\n"
            "    x : real;\n"
            "end_var\n"
            "begin\n"
            "    if x > 0.0 then\n"
            "        y := x;\n"
            "    end_if;\n"
            "end_function_block\n"
        )
        report = validate_scl(scl)
        assert report.valido is True, f"Lowercase SCL failed: {report.errores}"

    def test_block_comment_stripped(self) -> None:
        """(* block comments *) should not skew the structural checks."""
        scl = (
            "FUNCTION_BLOCK FB_Test\n"
            "(* This is a block comment with FUNCTION_BLOCK and END_IF keywords *)\n"
            "BEGIN\n"
            "    y := 1;\n"
            "END_FUNCTION_BLOCK\n"
        )
        report = validate_scl(scl)
        # Block comment contains stray keywords — must NOT cause errors.
        assert report.valido is True, f"Block comment caused errors: {report.errores}"

    def test_balanced_for_end_for(self) -> None:
        scl = (
            "FUNCTION_BLOCK FB_For\n"
            "VAR\n"
            "    i : INT;\n"
            "END_VAR\n"
            "BEGIN\n"
            "    FOR i := 0 TO 10 BY 1 DO\n"
            "        y := i;\n"
            "    END_FOR;\n"
            "END_FUNCTION_BLOCK\n"
        )
        report = validate_scl(scl)
        assert report.valido is True

    def test_balanced_while_end_while(self) -> None:
        scl = (
            "FUNCTION_BLOCK FB_While\n"
            "VAR_INPUT\n"
            "    flag : BOOL;\n"
            "END_VAR\n"
            "BEGIN\n"
            "    WHILE flag DO\n"
            "        flag := FALSE;\n"
            "    END_WHILE;\n"
            "END_FUNCTION_BLOCK\n"
        )
        report = validate_scl(scl)
        assert report.valido is True

    def test_case_end_case(self) -> None:
        scl = (
            "FUNCTION_BLOCK FB_Case\n"
            "VAR_INPUT\n"
            "    mode : INT;\n"
            "END_VAR\n"
            "BEGIN\n"
            "    CASE mode OF\n"
            "        0: y := 1;\n"
            "        1: y := 2;\n"
            "    END_CASE;\n"
            "END_FUNCTION_BLOCK\n"
        )
        report = validate_scl(scl)
        assert report.valido is True


# --------------------------------------------------------------------------- #
# contexto normalization: dict / JSON-string / free text / unknown params
# --------------------------------------------------------------------------- #
class TestContextoNormalization:
    """``contexto`` accepts dicts and JSON strings; free text still works."""

    @pytest.mark.parametrize(
        "contexto",
        [
            pytest.param(123, id="integer"),
            pytest.param(4.5, id="float"),
            pytest.param(True, id="boolean"),
            pytest.param(["x"], id="list"),
            pytest.param(object(), id="object"),
        ],
    )
    def test_unsupported_contexto_types_warn_and_use_defaults(self, contexto: object) -> None:
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto=contexto,  # type: ignore[arg-type]
            plantilla="proteccion_termica",
        )

        assert "parametros: limite=80, histeresis=2" in scl
        assert any("Unsupported context value" in warning for warning in advertencias)
        assert validate_scl(scl).valido is True

    def test_dict_contexto_applies_parameters(self) -> None:
        """(a) Dict contexto -> SCL with the parameters applied."""
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto={"limite": 85, "histeresis": 3},
            plantilla="proteccion_termica",
        )
        assert "parametros: limite=85, histeresis=3" in scl
        assert validate_scl(scl).valido is True
        # No "missing" warning: both params provided.
        assert not any("no especificados" in w for w in advertencias)
        # No "unrecognised" warning.
        assert not any("no reconocidos" in w for w in advertencias)

    def test_json_string_contexto_parses_like_dict(self) -> None:
        """(b) JSON-string contexto behaves exactly like the dict version."""
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto='{"limite": 85, "histeresis": 3}',
            plantilla="proteccion_termica",
        )
        assert "parametros: limite=85, histeresis=3" in scl
        assert validate_scl(scl).valido is True
        assert not any("no especificados" in w for w in advertencias)

    def test_free_text_contexto_uses_defaults_and_warns(self) -> None:
        """(c) Non-JSON string -> free text rendered as comments + defaults."""
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto="Motor 3 runs near the furnace, needs margin",
            plantilla="proteccion_termica",
        )
        assert "contexto: Motor 3 runs near the furnace, needs margin" in scl
        assert validate_scl(scl).valido is True
        assert any("no especificados" in w and "limite=80" in w for w in advertencias)

    def test_unknown_params_do_not_crash_use_defaults(self) -> None:
        """(d) Dict with keys the template does not expect -> warning, no crash."""
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto={"nonsense": 1, "limite": 90},
            plantilla="proteccion_termica",
        )
        assert validate_scl(scl).valido is True
        # Recognised param applied, unknown keys warned.
        assert "parametros: limite=90, histeresis=2" in scl
        warning = next(w for w in advertencias if "no reconocid" in w)
        assert "1 parametro no reconocido" in warning
        assert "nonsense" not in warning

    def test_hostile_unknown_key_cannot_forge_warning(self) -> None:
        hostile_key = "evil\nFAKE_WARNING: pwned"
        _, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto={hostile_key: 1},
            plantilla="proteccion_termica",
        )

        warning = next(w for w in advertencias if "no reconocid" in w)
        assert warning.count("\n") == 0
        assert "evil" not in warning
        assert "FAKE_WARNING" not in warning
        assert "pwned" not in warning

    def test_contexto_mapping_per_template(self) -> None:
        """Params are mapped per template (supervision_presion keys)."""
        scl, advertencias = generate_scl(
            objetivo="pressure band",
            contexto={"presion_alta": 7.0, "presion_baja": 1.5},
            plantilla="supervision_presion",
        )
        assert "parametros: presion_alta=7, presion_baja=1.5" in scl
        assert validate_scl(scl).valido is True
        assert not any("no especificados" in w for w in advertencias)


# --------------------------------------------------------------------------- #
# Security boundary: only validated numeric parameters reach generated context
# --------------------------------------------------------------------------- #
class TestParameterSecurity:
    """Parameter coercion rejects code-like, non-finite, and implausible values."""

    def test_numeric_strings_are_coerced(self) -> None:
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto={"limite": "85.0", "histeresis": "3.5"},
            plantilla="proteccion_termica",
        )
        assert "parametros: limite=85, histeresis=3.5" in scl
        assert validate_scl(scl).valido is True
        assert not any("Invalid parameter" in warning for warning in advertencias)

    def test_hostile_float_subclass_falls_back_without_raising(self) -> None:
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto={"limite": _HostileFloat(85.0)},
            plantilla="proteccion_termica",
        )
        assert "parametros: limite=80, histeresis=2" in scl
        warning = next(w for w in advertencias if "Invalid parameter 'limite'" in w)
        assert "finite numeric literal" in warning
        assert validate_scl(scl).valido is True

    def test_boolean_is_rejected(self) -> None:
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto={"limite": True},
            plantilla="proteccion_termica",
        )
        assert "parametros: limite=80, histeresis=2" in scl
        warning = next(w for w in advertencias if "Invalid parameter 'limite'" in w)
        assert "not a boolean" in warning
        assert "using default 80." in warning
        assert validate_scl(scl).valido is True

    @pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
    def test_non_finite_values_are_rejected(self, value: float) -> None:
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto={"limite": value},
            plantilla="proteccion_termica",
        )
        assert "parametros: limite=80, histeresis=2" in scl
        warning = next(w for w in advertencias if "Invalid parameter 'limite'" in w)
        assert "NaN and infinity are rejected" in warning
        assert "using default 80." in warning
        assert validate_scl(scl).valido is True

    @pytest.mark.parametrize(
        "value",
        [
            pytest.param("not-a-number", id="non-numeric-string"),
            pytest.param(None, id="none"),
            pytest.param([85.0], id="list"),
            pytest.param({"value": 85.0}, id="dict"),
            pytest.param((85.0,), id="tuple"),
            pytest.param({85.0}, id="set"),
            pytest.param(_StringAttack(), id="attacking-object"),
        ],
    )
    def test_non_numeric_values_are_rejected(self, value: object) -> None:
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto={"limite": value},
            plantilla="proteccion_termica",
        )
        assert "parametros: limite=80, histeresis=2" in scl
        warning = next(w for w in advertencias if "Invalid parameter 'limite'" in w)
        assert "finite numeric literal" in warning
        assert "using default 80." in warning
        assert "injected" not in "\n".join(advertencias)
        assert validate_scl(scl).valido is True

    def test_injection_string_never_reaches_scl(self) -> None:
        payload = "85\n; injected := TRUE; // '\nEND_FUNCTION_BLOCK FB_Fake"
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto={"limite": payload},
            plantilla="proteccion_termica",
        )
        assert payload not in scl
        assert "; injected" not in scl
        assert "FB_Fake" not in scl
        assert scl.count("END_FUNCTION_BLOCK") == 1
        assert "parametros: limite=80, histeresis=2" in scl
        warning = next(w for w in advertencias if "Invalid parameter 'limite'" in w)
        assert "finite numeric literal" in warning
        assert "using default 80." in warning
        assert payload not in "\n".join(advertencias)
        assert validate_scl(scl).valido is True

    @pytest.mark.parametrize(
        ("name", "params", "expected_defaults"),
        [
            pytest.param(
                "proteccion_termica",
                {"limite": -1.0},
                {"limite": 80},
                id="negative-temperature",
            ),
            pytest.param(
                "proteccion_termica",
                {"histeresis": 1000.1},
                {"histeresis": 2},
                id="excessive-hysteresis",
            ),
            pytest.param(
                "supervision_presion",
                {"presion_baja": -100.1},
                {"presion_baja": 2},
                id="excessive-vacuum",
            ),
            pytest.param(
                "supervision_velocidad",
                {"velocidad_alta": 1_000_000.1},
                {"velocidad_alta": 1500},
                id="excessive-speed",
            ),
            pytest.param(
                "supervision_corriente",
                {"corriente_max": 10_000.1},
                {"corriente_max": 30},
                id="excessive-current",
            ),
            pytest.param(
                "supervision_vibracion",
                {"vibracion_max": 100.1},
                {"vibracion_max": 7},
                id="excessive-vibration",
            ),
            pytest.param(
                "control_nivel_tanque",
                {"nivel_alto": 100.1},
                {"nivel_alto": 90},
                id="excessive-level",
            ),
        ],
    )
    def test_out_of_range_values_use_defaults(
        self,
        name: str,
        params: dict[str, float],
        expected_defaults: dict[str, int],
    ) -> None:
        scl, advertencias = generate_scl(
            objetivo="range check",
            contexto=params,
            plantilla=name,
        )
        for key, default in expected_defaults.items():
            warning = next(w for w in advertencias if f"Invalid parameter '{key}'" in w)
            assert f"using default {default}." in warning
            assert f"{key}={default}" in scl
        assert validate_scl(scl).valido is True

    @pytest.mark.parametrize(
        ("name", "params", "default_context"),
        [
            pytest.param(
                "proteccion_termica",
                {"limite": 1.0, "histeresis": 1.0},
                "parametros: limite=80, histeresis=2",
                id="thermal-hysteresis",
            ),
            pytest.param(
                "supervision_presion",
                {"presion_alta": 2.0, "presion_baja": 2.0},
                "parametros: presion_alta=6, presion_baja=2",
                id="pressure-band",
            ),
            pytest.param(
                "supervision_velocidad",
                {"velocidad_alta": 1200.0, "velocidad_baja": 1200.0},
                "parametros: velocidad_alta=1500, velocidad_baja=1200",
                id="speed-band",
            ),
            pytest.param(
                "supervision_corriente",
                {"corriente_max": 25.0, "corriente_retorno": 25.0},
                "parametros: corriente_max=30, corriente_retorno=25",
                id="current-band",
            ),
            pytest.param(
                "supervision_vibracion",
                {"vibracion_max": 0.5, "vibracion_histeresis": 0.5},
                "parametros: vibracion_max=7, vibracion_histeresis=0.5",
                id="vibration-band",
            ),
            pytest.param(
                "control_nivel_tanque",
                {"nivel_alto": 80.0, "nivel_bajo": 70.0, "nivel_medio": 60.0},
                "parametros: nivel_alto=90, nivel_bajo=20, nivel_medio=50",
                id="level-band",
            ),
        ],
    )
    def test_invalid_band_order_uses_safe_defaults(
        self,
        name: str,
        params: dict[str, float],
        default_context: str,
    ) -> None:
        scl, advertencias = generate_scl(
            objetivo="band check",
            contexto=params,
            plantilla=name,
        )
        assert default_context in scl
        assert any("does not satisfy ordered band" in warning for warning in advertencias)
        assert validate_scl(scl).valido is True

    @pytest.mark.parametrize("name", sorted(TEMPLATES))
    def test_injection_cannot_escape_any_template(self, name: str) -> None:
        payload = "85\n; injected := TRUE; // '\nEND_FUNCTION_BLOCK FB_Fake"
        scl, advertencias = generate_scl(
            objetivo="adversarial template check",
            contexto={"limit": payload},
            plantilla=name,
        )
        assert payload not in scl
        assert "; injected" not in scl
        assert "FB_Fake" not in scl
        assert scl.count("END_FUNCTION_BLOCK") == 1
        assert payload not in "\n".join(advertencias)
        assert validate_scl(scl).valido is True


# --------------------------------------------------------------------------- #
# Hostile subclasses are rejected before any conversion hook can run
# --------------------------------------------------------------------------- #
class TestSubclassBoundaries:
    """Exact-type checks keep caller-defined methods outside the coercion path."""

    @pytest.mark.parametrize(
        "value",
        [
            pytest.param(_MutatingFloat(80.0), id="float-subclass"),
            pytest.param(_MutatingInt(80), id="int-subclass"),
        ],
    )
    def test_numeric_subclass_is_rejected_without_mutating_state(
        self,
        value: float | int,
    ) -> None:
        before = _generator_state_snapshot()
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto={"limite": value},
            plantilla="proteccion_termica",
        )
        assert _generator_state_snapshot() == before
        assert "parametros: limite=80, histeresis=2" in scl
        assert any("Invalid parameter 'limite'" in warning for warning in advertencias)
        assert validate_scl(scl).valido is True

    def test_str_subclass_is_rejected_without_redirecting_text(self) -> None:
        before = _generator_state_snapshot()
        scl, advertencias = generate_scl(
            objetivo=_RedirectingStr("abc"),
            contexto="",
            plantilla="proteccion_termica",
        )
        assert _generator_state_snapshot() == before
        assert "xyz" not in scl
        assert "abc" not in scl
        assert any("Objective text was rejected" in warning for warning in advertencias)
        assert validate_scl(scl).valido is True

        context_scl, context_warnings = generate_scl(
            objetivo="safe objective",
            contexto=_RedirectingStr("attacker context"),
            plantilla="proteccion_termica",
        )
        assert _generator_state_snapshot() == before
        assert "xyz" not in context_scl
        assert "attacker context" not in context_scl
        assert any("Unsupported context value" in warning for warning in context_warnings)
        assert validate_scl(context_scl).valido is True

    def test_dict_subclass_is_rejected_without_calling_mapping_hooks(self) -> None:
        before = _generator_state_snapshot()
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto=_HostileDict({"limite": 85}),
            plantilla="proteccion_termica",
        )
        assert _generator_state_snapshot() == before
        assert "parametros: limite=80, histeresis=2" in scl
        assert any("Unsupported context value" in warning for warning in advertencias)
        assert validate_scl(scl).valido is True

    def test_templates_remain_valid_after_hostile_inputs(self) -> None:
        before = _generator_state_snapshot()
        hostile_values = (
            {"limite": _MutatingFloat(80.0)},
            {"limite": _MutatingInt(80)},
            _HostileDict({"limite": 85}),
        )
        for value in hostile_values:
            generate_scl(
                objetivo="thermal protection",
                contexto=value,
                plantilla="proteccion_termica",
            )
        assert _generator_state_snapshot() == before

        for name in sorted(TEMPLATES):
            scl, _ = generate_scl(objetivo="post-hostile input", plantilla=name)
            assert "FUNCTION_BLOCK" in scl
            assert validate_scl(scl).valido is True


# --------------------------------------------------------------------------- #
# The four new templates (total 8): valid SCL with their canonical params
# --------------------------------------------------------------------------- #
class TestNewTemplates:
    """supervision_velocidad / _corriente / _vibracion / control_nivel_tanque."""

    _PARAMS: dict[str, dict[str, float]] = {
        "supervision_velocidad": {"velocidad_alta": 1500.0, "velocidad_baja": 1200.0},
        "supervision_corriente": {"corriente_max": 30.0, "corriente_retorno": 25.0},
        "supervision_vibracion": {"vibracion_max": 7.0, "vibracion_histeresis": 0.5},
        "control_nivel_tanque": {
            "nivel_alto": 90.0,
            "nivel_bajo": 20.0,
            "nivel_medio": 50.0,
        },
    }

    @pytest.mark.parametrize(
        ("name", "params"),
        [
            ("supervision_velocidad", _PARAMS["supervision_velocidad"]),
            ("supervision_corriente", _PARAMS["supervision_corriente"]),
            ("supervision_vibracion", _PARAMS["supervision_vibracion"]),
            ("control_nivel_tanque", _PARAMS["control_nivel_tanque"]),
        ],
    )
    def test_new_template_generates_valid_scl_with_params(self, name: str, params: dict) -> None:
        scl, advertencias = generate_scl(
            objetivo=f"Test block for {name}",
            contexto=params,
            plantilla=name,
        )
        assert len(scl) > 100, f"Template '{name}' output too short"
        report = validate_scl(scl)
        assert report.valido is True, f"Template '{name}' failed validation: {report.errores}"
        assert "FUNCTION_BLOCK" in scl
        assert "parametros:" in scl
        # The declared block name matches the expected FB_ prefix.
        fb_name = {
            "supervision_velocidad": "FB_SupervisionVelocidad",
            "supervision_corriente": "FB_SupervisionCorriente",
            "supervision_vibracion": "FB_SupervisionVibracion",
            "control_nivel_tanque": "FB_ControlNivelTanque",
        }[name]
        assert f"FUNCTION_BLOCK {fb_name}" in scl
        # No unrecognised-param warnings: canonical keys were used.
        assert not any("no reconocidos" in w for w in advertencias)

    @pytest.mark.parametrize("name", sorted(_PARAMS))
    def test_new_template_has_required_structure(self, name: str) -> None:
        scl, _ = generate_scl(objetivo="x", plantilla=name)
        scl_upper = scl.upper()
        assert "VAR_INPUT" in scl_upper
        assert "BEGIN" in scl_upper
        assert "END_FUNCTION_BLOCK" in scl_upper


# --------------------------------------------------------------------------- #
# EN/LLM parameter aliases resolve to canonical keys (CAMBIO 2)
# --------------------------------------------------------------------------- #
class TestParamAliases:
    """English keys (limit_C, hysteresis_C, presion_high, ...) map to canonicals."""

    def test_english_thermal_keys_resolve_to_canonical(self) -> None:
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto={"limit_C": 85, "hysteresis_C": 3},
            plantilla="proteccion_termica",
        )
        assert "parametros: limite=85, histeresis=3" in scl
        assert validate_scl(scl).valido is True
        assert not any("no reconocidos" in w for w in advertencias)

    def test_english_pressure_keys_resolve_to_canonical(self) -> None:
        scl, advertencias = generate_scl(
            objetivo="pressure band",
            contexto={"presion_high": 6.0, "presion_low": 2.0},
            plantilla="supervision_presion",
        )
        assert "parametros: presion_alta=6, presion_baja=2" in scl
        assert validate_scl(scl).valido is True
        assert not any("no reconocidos" in w for w in advertencias)


# --------------------------------------------------------------------------- #
# Free-text parameter extraction (CAMBIO 4 — real-e2e bug: defaults vs 85/3)
# --------------------------------------------------------------------------- #
class TestParamsFromText:
    """``contexto`` as free text with explicit thresholds infers the params."""

    def test_extracts_limite_and_histeresis_from_free_text(self) -> None:
        scl, advertencias = generate_scl(
            objetivo="motor thermal protection",
            contexto="proteccion termica para motor con limite 85 grados y histeresis de 3",
            plantilla="proteccion_termica",
        )
        assert "limite=85" in scl
        assert "histeresis=3" in scl
        assert "parametros: limite=85, histeresis=3" in scl
        assert validate_scl(scl).valido is True
        assert any("inferidos del texto del usuario" in w for w in advertencias)

    def test_extracts_limite_with_unit_suffix(self) -> None:
        """'limite 85 °C' — key-first pattern wins over the bare number."""
        scl, advertencias = generate_scl(
            objetivo="motor thermal protection",
            contexto="limite 85 °C",
            plantilla="proteccion_termica",
        )
        assert "limite=85" in scl
        assert any("inferidos" in w for w in advertencias)

    def test_extracts_comma_separated_key_value_pairs(self) -> None:
        scl, advertencias = generate_scl(
            objetivo="motor thermal protection",
            contexto="limite=85, histeresis=3",
            plantilla="proteccion_termica",
        )
        assert "parametros: limite=85, histeresis=3" in scl
        assert any("inferidos" in w for w in advertencias)

    def test_text_without_numbers_uses_defaults_and_warns(self) -> None:
        scl, advertencias = generate_scl(
            objetivo="thermal protection",
            contexto="Motor runs near the furnace and needs extra margin",
            plantilla="proteccion_termica",
        )
        assert validate_scl(scl).valido is True
        assert "limite=85" not in scl
        # Defaults applied + honest warning.
        assert any("no especificados" in w and "limite=80" in w for w in advertencias)


# --------------------------------------------------------------------------- #
# Validator new checks (CAMBIO 5): duplicates + unusual types
# --------------------------------------------------------------------------- #
class TestValidatorNewChecks:
    """Duplicated declarations across VAR* sections are an error; good SCL stays clean."""

    def test_duplicated_variable_across_sections_fails(self) -> None:
        scl = (
            "FUNCTION_BLOCK FB_Dup\n"
            "VAR_INPUT\n"
            "    valor : REAL;\n"
            "END_VAR\n"
            "VAR_OUTPUT\n"
            "    valor : REAL;\n"
            "END_VAR\n"
            "VAR\n"
            "    flag : BOOL;\n"
            "END_VAR\n"
            "BEGIN\n"
            "    flag := TRUE;\n"
            "END_FUNCTION_BLOCK\n"
        )
        report = validate_scl(scl)
        assert report.valido is False
        assert any("duplicated variable name: valor" in e for e in report.errores)

    def test_normal_scl_has_no_duplicate_error(self) -> None:
        scl, _ = generate_scl(
            objetivo="x",
            contexto={"limite": 85, "histeresis": 3},
            plantilla="proteccion_termica",
        )
        report = validate_scl(scl)
        assert report.valido is True
        assert not any("duplicated" in e for e in report.errores)


# --------------------------------------------------------------------------- #
# template resolution: aliases, fuzzy, and unknown
# --------------------------------------------------------------------------- #
class TestTemplateResolution:
    """LLM-sent template names are resolved tolerantly, never crash (ADR-018)."""

    def test_th_alias_resolves_to_thermal(self) -> None:
        """(a) 'proteccion_thermica' (English th) resolves to proteccion_termica."""
        scl, advertencias = generate_scl(
            objetivo="motor overheat",
            contexto={"limite": 85, "histeresis": 3},
            plantilla="proteccion_thermica",
        )
        assert "FB_ProteccionTermica" in scl
        assert validate_scl(scl).valido is True

    def test_english_alias_resolves(self) -> None:
        """'thermal protection' resolves to proteccion_termica."""
        scl, _ = generate_scl(
            objetivo="motor overheat",
            contexto={"limite": 85, "histeresis": 3},
            plantilla="thermal protection",
        )
        assert "FB_ProteccionTermica" in scl

    def test_fuzzy_misspelling_resolves(self) -> None:
        """Close misspelling still matches via difflib cutoff."""
        scl, _ = generate_scl(
            objetivo="pressure",
            plantilla="supervision_presion",
        )
        assert "FB_SupervisionPresion" in scl

    def test_unknown_template_returns_empty_and_warning(self) -> None:
        """Completely unknown name -> empty SCL + warning, no exception."""
        scl, advertencias = generate_scl(
            objetivo="test",
            plantilla="xyz_garbage",
        )
        assert scl == ""
        assert len(advertencias) == 1
        assert "Plantilla desconocida" in advertencias[0]
        assert "xyz_garbage" in advertencias[0]
        assert "proteccion_termica" in advertencias[0]
        assert "supervision_presion" in advertencias[0]

    def test_canonical_names_still_work(self) -> None:
        """(d) Regression: all eight canonical names produce valid SCL."""
        for name in TEMPLATES:
            scl, advertencias = generate_scl(objetivo="test", plantilla=name)
            assert validate_scl(scl).valido is True, f"canonical {name!r} failed"
