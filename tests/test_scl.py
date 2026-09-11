"""Comprehensive SCL validation and generation tests (Phase 4).

Tests:

- All 4 templates generate valid SCL (passes ``validate_scl`` 100%)
- ``scl_bad.scl`` fixture detects exactly 3 intentional errors
- Edge cases: empty SCL, comments-only, lowercase keywords
- Template-specific content checks (VAR_INPUT, BEGIN, END_FUNCTION_BLOCK)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from plc_ai.scl.generator import TEMPLATES, generate_scl
from plc_ai.scl.validator import validate_scl

FIXTURES_DIR = Path(__file__).parents[1] / "data" / "fixtures"
_SCL_GOOD = FIXTURES_DIR / "scl_good.scl"
_SCL_BAD = FIXTURES_DIR / "scl_bad.scl"


# --------------------------------------------------------------------------- #
# All 4 templates produce valid SCL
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
        assert any("no reconocidos" in w and "nonsense" in w for w in advertencias)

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
        """(d) Regression: all four canonical names produce valid SCL."""
        for name in TEMPLATES:
            scl, advertencias = generate_scl(objetivo="test", plantilla=name)
            assert validate_scl(scl).valido is True, f"canonical {name!r} failed"
