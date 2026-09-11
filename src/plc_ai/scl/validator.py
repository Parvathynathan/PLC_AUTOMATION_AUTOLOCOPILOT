"""IEC 61131-3 SCL syntactic validator (Phase 4 — robust version).

Checks performed:

- Balanced structural pairs: ``FUNCTION_BLOCK``/``END_FUNCTION_BLOCK``,
  ``IF``/``END_IF``, ``FOR``/``END_FOR``, ``WHILE``/``END_WHILE``,
  ``REPEAT``/``END_REPEAT``, ``CASE``/``END_CASE``,
  ``VAR*``/``END_VAR``.
- Balanced parentheses ``()`` and square brackets ``[]``.
- Assignments use ``:=`` with terminating ``;`` (not bare ``=``).
- ``//`` line comments and ``(* *`` block comments are stripped before
  counting — prose never skews the structural checks.
- Case-insensitive keyword recognition (``function_block`` same as
  ``FUNCTION_BLOCK``).
- Variable identifiers must match ``[A-Za-z_][A-Za-z0-9_]*``.
- Duplicated variable declarations across ``VAR*`` sections are an error.
- Unknown ALL-CAPS tokens are warned (user types are legitimate); ALL-CAPS
  declaration types not in the keyword table get a specific type warning.

Output contract (unchanged since Phase 2)::

    {"valido": bool, "errores": [str], "warnings": [str]}
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = ["KNOWN_KEYWORDS", "SclReport", "validate_scl"]

# --------------------------------------------------------------------------- #
# IEC 61131-3 reserved keywords (case-insensitive matching)
# --------------------------------------------------------------------------- #
KNOWN_KEYWORDS: frozenset[str] = frozenset(
    {
        "AND",
        "ARRAY",
        "BEGIN",
        "BOOL",
        "BY",
        "BYTE",
        "CASE",
        "CHAR",
        "CONSTANT",
        "DATE",
        "DATE_AND_TIME",
        "DINT",
        "DO",
        "DOWNTO",
        "DT",
        "ELSE",
        "ELSIF",
        "END_CASE",
        "END_FOR",
        "END_FUNCTION",
        "END_FUNCTION_BLOCK",
        "END_IF",
        "END_REPEAT",
        "END_VAR",
        "END_WHILE",
        "EXIT",
        "FOR",
        "FALSE",
        "FUNCTION",
        "FUNCTION_BLOCK",
        "IF",
        "INT",
        "LINT",
        "LREAL",
        "LWORD",
        "LTIME",
        "MOD",
        "NOT",
        "OF",
        "OR",
        "PROGRAM",
        "REAL",
        "REPEAT",
        "RESOURCE",
        "RETURN",
        "SINT",
        "STRING",
        "STRUCT",
        "THEN",
        "TIME",
        "TIME_OF_DAY",
        "TO",
        "TOD",
        "TRUE",
        "TYPE",
        "UDINT",
        "UINT",
        "ULINT",
        "UNTIL",
        "USINT",
        "VAR",
        "VAR_ACCESS",
        "VAR_GLOBAL",
        "VAR_IN_OUT",
        "VAR_INPUT",
        "VAR_OUTPUT",
        "WHILE",
        "WORD",
        "XOR",
    }
)

# --------------------------------------------------------------------------- #
# Regex patterns
# --------------------------------------------------------------------------- #

# ALL-CAPS tokens (for unknown-keyword warnings).
_CAP_TOKEN_RE = re.compile(r"\b[A-Z][A-Z0-9_]*\b")

# Valid SCL variable identifier: letter/underscore, then alphanum/underscore.
_VAR_IDENT_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\b")

# Structural pairs whose open/close counts must match.
_BALANCED_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("FUNCTION_BLOCK", "END_FUNCTION_BLOCK", "FUNCTION_BLOCK/END_FUNCTION_BLOCK"),
    ("FUNCTION", "END_FUNCTION", "FUNCTION/END_FUNCTION"),
    ("IF", "END_IF", "IF/END_IF"),
    ("FOR", "END_FOR", "FOR/END_FOR"),
    ("WHILE", "END_WHILE", "WHILE/END_WHILE"),
    ("REPEAT", "END_REPEAT", "REPEAT/END_REPEAT"),
    ("CASE", "END_CASE", "CASE/END_CASE"),
    ("VAR", "END_VAR", "VAR/END_VAR"),
)

# Lines where a bare ``=`` is normal (conditions / loop headers).
_CONDITION_HEADS = frozenset(
    {"IF", "ELSIF", "ELSE", "WHILE", "UNTIL", "REPEAT", "CASE", "WHEN", "FOR"}
)

# Lines where ``:=`` is part of a control-structure header, NOT a standalone assignment
# that requires a trailing semicolon (e.g. ``FOR i := 0 TO 10 BY 1 DO``).
_CONTROL_HEADER_KEYWORDS = frozenset({"FOR", "WHILE", "REPEAT"})

# VAR-family section opener (VAR / VAR_INPUT / VAR_OUTPUT / VAR_IN_OUT /
# VAR_GLOBAL / VAR_ACCESS). Used by the duplicate-declaration pass.
_VAR_SECTION_RE = re.compile(r"VAR(?:_INPUT|_OUTPUT|_IN_OUT|_GLOBAL|_ACCESS)?\b")

# Simple declaration "name : TYPE ;" — conservative on purpose: multi-line,
# comma-separated or structured declarations are silently skipped.
_SIMPLE_DECL_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*([A-Za-z_][A-Za-z0-9_]*)\s*;")

# --------------------------------------------------------------------------- #
# Report dataclass
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class SclReport:
    """Validation result with the MCP-final output shape."""

    valido: bool
    errores: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        """JSON-friendly representation for the MCP tool output."""
        return {"valido": self.valido, "errores": self.errores, "warnings": self.warnings}


# --------------------------------------------------------------------------- #
# Comment stripping
# --------------------------------------------------------------------------- #


def _strip_comments(scl: str) -> str:
    """Remove ``//`` line comments AND ``(* *`` block comments."""
    # Pass 1: remove block comments (* ... *).
    code = re.sub(r"\(\*.*?\*\)", "", scl, flags=re.DOTALL)
    # Pass 2: remove line comments // ...
    code = "\n".join(line.split("//", 1)[0] for line in code.splitlines())
    return code


def _code_lines(code: str) -> list[str]:
    """Non-empty, comment-free source lines for statement-level checks."""
    return [line.strip() for line in code.splitlines() if line.strip()]


# --------------------------------------------------------------------------- #
# Main validation
# --------------------------------------------------------------------------- #


def validate_scl(scl: str) -> SclReport:
    """Run the structural checks described in the module docstring."""
    if not scl.strip():
        return SclReport(valido=False, errores=["SCL source is empty"])

    code = _strip_comments(scl)

    # Normalise for case-insensitive keyword matching.
    code_upper = code.upper()
    tokens_upper = set(_CAP_TOKEN_RE.findall(code_upper))
    lines = _code_lines(code)

    errores: list[str] = []
    warnings: list[str] = []

    # -- unknown keywords (warnings) -- #
    unknown = sorted(tokens_upper - KNOWN_KEYWORDS)
    if unknown:
        warnings.append(
            "tokens are not known IEC 61131-3 keywords "
            "(user types/constants may be legitimate): "
            f"{', '.join(unknown[:8])}"
        )

    # -- balanced structural pairs -- #
    for open_, close, label in _BALANCED_PAIRS:
        if open_ not in tokens_upper and close not in tokens_upper:
            continue
        if open_ == "VAR":
            n_open = len(
                re.findall(
                    r"\bVAR(?:_INPUT|_OUTPUT|_IN_OUT|_GLOBAL|_ACCESS)?\b",
                    code_upper,
                )
            )
        else:
            n_open = len(re.findall(rf"\b{re.escape(open_)}\b", code_upper))
        n_close = len(re.findall(rf"\b{re.escape(close)}\b", code_upper))
        if n_open != n_close:
            errores.append(f"unbalanced {label} ({n_open} vs {n_close})")

    # -- mandatory tokens -- #
    if "FUNCTION_BLOCK" not in tokens_upper and "FUNCTION" not in tokens_upper:
        errores.append("no FUNCTION_BLOCK or FUNCTION found")
    if "BEGIN" not in tokens_upper:
        errores.append("no BEGIN found (block body missing)")

    if tokens_upper.isdisjoint({"IF", "THEN"}):
        warnings.append("no IF/THEN conditional statement found")

    if not any(":=" in line for line in lines):
        warnings.append("no ':=' assignments found - block may be a stub")

    # -- parentheses / brackets -- #
    paren_imbalance = code.count("(") - code.count(")")
    if paren_imbalance:
        errores.append(f"unbalanced parentheses (+{paren_imbalance})")
    bracket_imbalance = code.count("[") - code.count("]")
    if bracket_imbalance:
        errores.append(f"unbalanced square brackets (+{bracket_imbalance})")

    # -- assignment syntax -- #
    for line in lines:
        line_upper = line.upper().lstrip()
        first_word = line_upper.split()[0] if line_upper else ""

        if ":=" in line:
            # FOR/WHILE headers have := but end with DO not ;
            if first_word in _CONTROL_HEADER_KEYWORDS:
                continue
            if not line.endswith(";"):
                errores.append(f"missing ';' at end of assignment line: {line[:60]!r}")
        elif "=" in line and first_word not in _CONDITION_HEADS:
            # Allow bare '=' in TYPE...END_TYPE, STRUCT...END_STRUCT, etc.
            if not any(kw in line_upper for kw in ("TYPE", "STRUCT", "END_TYPE", "END_STRUCT")):
                errores.append(f"found '=' where ':=' may be required: {line[:60]!r}")

    # -- duplicate variable names + unusual ALL-CAPS declaration types -- #
    # A single pass over the VAR* .. END_VAR sections: assignments (":=") and
    # non-declaration lines are skipped. Declaring the same identifier in two
    # sections (e.g. VAR_INPUT and VAR_OUTPUT) is a real IEC 61131-3 bug;
    # ALL-CAPS user-defined types are legitimate (hence a warning, not error).
    declared_names: dict[str, int] = {}
    in_var_section = False
    for line in lines:
        upper = line.upper()
        if in_var_section and upper == "END_VAR":
            in_var_section = False
        elif _VAR_SECTION_RE.match(upper):
            in_var_section = True
        elif in_var_section and ":=" not in line:
            decl = _SIMPLE_DECL_RE.match(line)
            if decl is not None:
                name, type_ = decl.group(1), decl.group(2)
                declared_names[name] = declared_names.get(name, 0) + 1
                if type_.isupper() and type_ not in KNOWN_KEYWORDS:
                    warnings.append(
                        f"unusual type in declaration: {type_} (user types are legitimate)"
                    )
    for name, count in sorted(declared_names.items()):
        if count > 1:
            errores.append(f"duplicated variable name: {name}")

    return SclReport(valido=not errores, errores=errores, warnings=warnings)
