#!/usr/bin/env python3
"""CLI for plc-ai-agent — interactive demo and scripting interface.

Wraps the MCP server tools in a human-friendly command line. The CLI
reuses PlcMcpServer internally so logic is never duplicated.

Usage examples::

    python3 scripts/cli.py tags motor
    python3 scripts/cli.py estado
    python3 scripts/cli.py alarmas
    python3 scripts/cli.py historico motor.temp_C
    python3 scripts/cli.py crear-ot --maquina motor --prioridad alta \
        --descripcion "Temperatura elevada" --accion "Revisar ventilacion"
    python3 scripts/cli.py ot list
    python3 scripts/cli.py ot close <id_ot> --resultado reparado
    python3 scripts/cli.py scl generador --plantilla proteccion_termica \
        --objetivo "Proteccion motor" --parametros '{"limite": 85}'
    python3 scripts/cli.py scl validar path/to/file.scl
    python3 scripts/cli.py --json tags motor
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Silence asyncua/Ollama INFO noise; only warnings/errors reach the user.
logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
logging.getLogger("asyncua").setLevel(logging.ERROR)

from plc_ai.cmms import (  # noqa: E402
    cerrar_orden,
    create_work_order,
    exportar_cmms,
    listar_ordenes,
)
from plc_ai.mcp.server import PlcMcpServer  # noqa: E402
from plc_ai.opcua_simulator import DEFAULT_SPECS  # noqa: E402
from plc_ai.scl import generate_scl, validate_scl  # noqa: E402


def _monitored_tags() -> list[str]:
    """Default tag table (mirrors ``PlcMcpServer._MONITORED_TAGS``).

    The MCP server derives its table from ``DEFAULT_SPECS``; the CLI does the
    same so ``tags all`` agrees with ``leer_estado``/``leer_alarmas``.
    """
    return [f"{machine.name}.{tag.name}" for machine in DEFAULT_SPECS for tag in machine.tags]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _json_out(data: object, *, compact: bool = False) -> None:
    """Print data as JSON to stdout."""
    opts: dict[str, object] = {"ensure_ascii": False, "indent": None if compact else 2}
    print(json.dumps(data, **opts))


def _text_out(data: object) -> None:
    """Pretty-print data as readable text."""
    if isinstance(data, dict):
        for key, val in data.items():
            print(f"  {key}: {val}")
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                print("  " + ", ".join(f"{k}={v}" for k, v in item.items()))
            else:
                print(f"  {item}")
    else:
        print(data)


# --------------------------------------------------------------------------- #
# async handlers (reusing PlcMcpServer)
# --------------------------------------------------------------------------- #
async def _cmd_tags(args: argparse.Namespace, use_json: bool) -> None:
    async with PlcMcpServer(use_simulator=True) as server:
        tag_names = _monitored_tags() if args.tags == "all" else [args.tags]
        res = await server.call_tool("leer_tags", {"tags": tag_names})
        data = json.loads(res.content[0].text)
        if use_json:
            _json_out(data)
        else:
            for tag in data.get("tags", []):
                print(
                    f"  {tag['name']:30s} = {tag['value']:>10.2f} {tag['unit']} "
                    f"[q={tag['quality']}]"
                )


async def _cmd_estado(args: argparse.Namespace, use_json: bool) -> None:
    async with PlcMcpServer(use_simulator=True) as server:
        res = await server.call_tool("leer_estado", {})
        data = json.loads(res.content[0].text)
        _json_out(data) if use_json else _text_out(data)


async def _cmd_alarmas(args: argparse.Namespace, use_json: bool) -> None:
    async with PlcMcpServer(use_simulator=True) as server:
        res = await server.call_tool("leer_alarmas", {"active_only": args.active_only})
        data = json.loads(res.content[0].text)
        alarms = data.get("alarms", [])
        if use_json:
            _json_out(data)
        elif not alarms:
            print("  No active alarms.")
        else:
            for alarm in alarms:
                print(f"  [{alarm['level']:5s}] {alarm['tag']:30s} {alarm['text']}")


async def _cmd_historico(args: argparse.Namespace, use_json: bool) -> None:
    async with PlcMcpServer(use_simulator=True) as server:
        res = await server.call_tool(
            "historial_sensores",
            {"tags": [args.tag], "agg": args.agg},
        )
        data = json.loads(res.content[0].text)
        if use_json:
            _json_out(data)
        else:
            for series in data.get("series", []):
                print(f"  {series['tag']} ({len(series['points'])} points):")
                for pt in series["points"][:5]:
                    print(f"    {pt['t']}  {pt['v']:.2f}")
                if len(series["points"]) > 5:
                    print(f"    ... ({len(series['points']) - 5} more)")


async def _cmd_crear_ot(args: argparse.Namespace, use_json: bool) -> None:
    import os

    ot_dir = os.getenv("OT_DIR", "./data/work_orders")
    record = create_work_order(
        maquina=args.maquina,
        prioridad=args.prioridad,
        descripcion=args.descripcion,
        accion=args.accion or "Pendiente",
        ot_dir=ot_dir,
    )
    _json_out(record) if use_json else print(f"  OT creada: {record['id_ot']} [{record['estado']}]")


async def _cmd_ot_list(args: argparse.Namespace, use_json: bool) -> None:
    import os

    ot_dir = os.getenv("OT_DIR", "./data/work_orders")
    orders = listar_ordenes(ot_dir, estado=args.estado)
    if use_json:
        _json_out(orders)
    elif not orders:
        print("  No work orders found.")
    else:
        for order in orders:
            estado = order.get("estado", "?")
            maquina = order.get("maquina", "?")
            prioridad = order.get("prioridad", "?")
            print(
                f"  {order['id_ot']}  [{estado:7s}] {maquina:8s} {prioridad:7s} {order.get('descripcion', '')[:40]}"
            )


async def _cmd_ot_close(args: argparse.Namespace, use_json: bool) -> None:
    import os

    ot_dir = os.getenv("OT_DIR", "./data/work_orders")
    result = cerrar_orden(
        args.id_ot,
        ot_dir,
        resultado=args.resultado,
        observaciones=args.observaciones or "",
    )
    if use_json:
        _json_out(result)
    elif "error" in result:
        print(f"  Error: {result['error']}")
    else:
        print(f"  OT {result['id_ot']} cerrada: {result['resultado']}")


async def _cmd_scl_generador(args: argparse.Namespace, use_json: bool) -> None:
    contexto = ""
    if args.parametros:
        try:
            contexto = json.loads(args.parametros)
        except json.JSONDecodeError:
            contexto = args.parametros
    scl, advertencias = generate_scl(
        objetivo=args.objetivo,
        contexto=contexto,
        plantilla=args.plantilla,
    )
    if use_json:
        _json_out({"scl": scl, "advertencias": advertencias})
    else:
        if scl:
            print(scl)
        else:
            print("  Error: no SCL generated.")
        for w in advertencias:
            print(f"  Warning: {w}")


async def _cmd_scl_validar(args: argparse.Namespace, use_json: bool) -> None:
    scl_text = Path(args.archivo).read_text(encoding="utf-8")
    report = validate_scl(scl_text)
    if use_json:
        _json_out({"valido": report.valido, "errores": report.errores, "warnings": report.warnings})
    else:
        print(f"  Valido: {report.valido}")
        if report.errores:
            for err in report.errores:
                print(f"  Error: {err}")
        if report.warnings:
            for warn in report.warnings:
                print(f"  Warning: {warn}")


# --------------------------------------------------------------------------- #
# argument parser
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="PLC AI Agent CLI — diagnostics and SCL assistance",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    # Shared flag: accepted both before and after the subcommand.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="JSON output (for scripting)")
    parser.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="command", help="command to run")

    # --- tags ---
    p_tags = sub.add_parser("tags", parents=[common], help="Read PLC tags")
    p_tags.add_argument("tags", nargs="?", default="all", help="Tag name or 'all'")
    # --- estado ---
    sub.add_parser("estado", parents=[common], help="Show PLC connection status")
    # --- alarmas ---
    p_alarmas = sub.add_parser("alarmas", parents=[common], help="Show active alarms")
    p_alarmas.add_argument(
        "--all",
        dest="active_only",
        action="store_false",
        default=True,
        help="Include inactive alarms",
    )
    # --- historico ---
    p_historico = sub.add_parser("historico", parents=[common], help="Show tag history")
    p_historico.add_argument("tag", help="Tag name (e.g. motor.temp_C)")
    p_historico.add_argument("--agg", default="raw", choices=["raw", "avg"], help="Aggregation")
    # --- crear-ot ---
    p_ot_crear = sub.add_parser("crear-ot", parents=[common], help="Create a work order")
    p_ot_crear.add_argument("--maquina", required=True, help="Machine name")
    p_ot_crear.add_argument("--prioridad", required=True, help="Priority: baja/media/alta/critica")
    p_ot_crear.add_argument("--descripcion", required=True, help="Description")
    p_ot_crear.add_argument("--accion", default="", help="Corrective action")
    # --- ot ---
    p_ot = sub.add_parser("ot", parents=[common], help="Work order management")
    ot_sub = p_ot.add_subparsers(dest="ot_command")
    p_ot_list = ot_sub.add_parser("list", parents=[common], help="List work orders")
    p_ot_list.add_argument("--estado", default=None, help="Filter by state")
    p_ot_close = ot_sub.add_parser("close", parents=[common], help="Close a work order")
    p_ot_close.add_argument("id_ot", help="Order ID")
    p_ot_close.add_argument("--resultado", required=True, help="Result")
    p_ot_close.add_argument("--observaciones", default="", help="Notes")
    # --- scl ---
    p_scl = sub.add_parser("scl", parents=[common], help="SCL generation and validation")
    scl_sub = p_scl.add_subparsers(dest="scl_command")
    p_scl_gen = scl_sub.add_parser("generador", parents=[common], help="Generate SCL from template")
    p_scl_gen.add_argument("--plantilla", required=True, help="Template name")
    p_scl_gen.add_argument("--objetivo", required=True, help="Objective description")
    p_scl_gen.add_argument("--parametros", default="", help="JSON params, e.g. '{\"limite\": 85}'")
    p_scl_val = scl_sub.add_parser("validar", parents=[common], help="Validate SCL file")
    p_scl_val.add_argument("archivo", help="Path to .scl file")
    # --- export-csv ---
    p_export = sub.add_parser("export-csv", parents=[common], help="Export work orders to CSV")
    p_export.add_argument("--output", default="cmms_export.csv", help="Output CSV path")

    return parser


# --------------------------------------------------------------------------- #
# dispatch
# --------------------------------------------------------------------------- #
def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    use_json: bool = getattr(args, "json", False)

    if args.command is None:
        parser.print_help()
        sys.exit(0)

    dispatch = {
        "tags": _cmd_tags,
        "estado": _cmd_estado,
        "alarmas": _cmd_alarmas,
        "historico": _cmd_historico,
        "crear-ot": _cmd_crear_ot,
    }

    if args.command == "ot":
        if args.ot_command == "list":
            asyncio.run(_cmd_ot_list(args, use_json))
        elif args.ot_command == "close":
            asyncio.run(_cmd_ot_close(args, use_json))
        else:
            parser.parse_args(["ot", "--help"])
    elif args.command == "scl":
        if args.scl_command == "generador":
            asyncio.run(_cmd_scl_generador(args, use_json))
        elif args.scl_command == "validar":
            asyncio.run(_cmd_scl_validar(args, use_json))
        else:
            parser.parse_args(["scl", "--help"])
    elif args.command == "export-csv":
        import os

        ot_dir = os.getenv("OT_DIR", "./data/work_orders")
        csv_text = exportar_cmms(ot_dir, args.output)
        lines = csv_text.strip().splitlines()
        if use_json:
            _json_out({"file": args.output, "rows": len(lines) - 1, "csv": csv_text})
        else:
            print(f"  Exported {len(lines) - 1} orders to {args.output}")
    elif args.command in dispatch:
        asyncio.run(dispatch[args.command](args, use_json))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
