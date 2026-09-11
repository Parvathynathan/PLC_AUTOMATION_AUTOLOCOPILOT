# CLI Examples

Practical reference for every `scripts/cli.py` subcommand. All examples use
the bundled simulator (`PLC_USE_SIMULATOR=true` by default) — no hardware,
no network, no LLM required.

---

## PLC monitoring

### `estado` — connection and uptime

```bash
python3 scripts/cli.py estado
# Human-readable:
#   plc: opc.tcp://127.0.0.1:4840
#   mode: SIMULATOR
#   last_scan_ms: 50.0
#   uptime_s: 0.0

python3 scripts/cli.py estado --json
# { "plc": "opc.tcp://127.0.0.1:4840", "mode": "SIMULATOR", ... }
```

### `tags` — read live tag values

```bash
python3 scripts/cli.py tags all              # all 10 monitored tags
python3 scripts/cli.py tags motor.temp_C     # single tag
python3 scripts/cli.py --json tags all       # JSON for scripting
```

Each tag includes `name`, `value`, `unit`, `timestamp`, and OPC UA `quality`
(`1` = good, `0` = bad).

### `alarmas` — active alarms

```bash
python3 scripts/cli.py alarmas               # active only (default)
python3 scripts/cli.py alarmas --all         # include inactive history
python3 scripts/cli.py --json alarmas        # JSON
```

### `historico` — historical tag series

First generate the history CSV (runtime data, gitignored):

```bash
PYTHONPATH=src python3 -m plc_ai.data_gen --days 7
```

Then query:

```bash
python3 scripts/cli.py historico motor.temp_C
python3 scripts/cli.py historico bomba.presion_bar --agg avg
python3 scripts/cli.py --json historico motor.temp_C
```

---

## CMMS (work orders)

### `crear-ot` — create a work order

```bash
python3 scripts/cli.py crear-ot \
    --maquina motor --prioridad alta \
    --descripcion "Motor temperature above limit" \
    --accion "Inspect cooling fan"

python3 scripts/cli.py --json crear-ot \
    --maquina bomba --prioridad media \
    --descripcion "Pump seal leak" --accion "Replace seal"
# { "id_ot": "a1b2c3d4", "maquina": "bomba", "estado": "abierta", ... }
```

Valid machines: `motor`, `bomba`, `cinta`.
Valid priorities: `baja`, `media`, `alta`, `critica`.

### `ot list` / `ot close`

```bash
python3 scripts/cli.py ot list                      # all orders
python3 scripts/cli.py ot list --estado abierta      # filter by state
python3 scripts/cli.py --json ot list

python3 scripts/cli.py ot close a1b2c3d4 \
    --resultado reparado --observaciones "Seal replaced"
python3 scripts/cli.py --json ot close a1b2c3d4 \
    --resultado reparado
```

### `export-csv` — SAP-PM-style CSV export

```bash
python3 scripts/cli.py export-csv                          # writes cmms_export.csv
python3 scripts/cli.py export-csv --output report.csv
python3 scripts/cli.py --json export-csv --output report.csv
```

---

## SCL generation and validation

### `scl generador` — deterministic SCL from template

Available templates: `proteccion_termica`, `control_arranque_parada`,
`acumulador_horas`, `supervision_presion`.

```bash
python3 scripts/cli.py scl generador \
    --plantilla proteccion_termica \
    --objetivo "Protect conveyor motor from overheating" \
    --parametros '{"limite": 85, "histeresis": 3}'

python3 scripts/cli.py --json scl generador \
    --plantilla proteccion_termica \
    --objetivo "Thermal protection" \
    --parametros '{"limite": 80}'
```

The output includes the complete SCL block plus `advertencias` (honest
warnings about what the LLM parameterized vs. what needs human review).

### `scl validar` — IEC 61131-3 structural validator

```bash
python3 scripts/cli.py scl validar data/fixtures/scl_good.scl
# Valido: True

python3 scripts/cli.py --json scl validar data/fixtures/scl_bad.scl
# { "valido": false,
#   "errores": [
#     "unbalanced IF/END_IF (1 vs 0)",
#     "missing ';' at end of assignment line: ...",
#     "found '=' where ':=' may be required: ..." ],
#   "warnings": [...] }
```

---

## Notes

- `--json` can be placed **before** or **after** the subcommand — both work.
  ```bash
  python3 scripts/cli.py --json tags motor.temp_C   # valid
  python3 scripts/cli.py tags motor.temp_C --json    # valid
  ```
- The simulator starts automatically when a PLC-facing command runs
  (`tags`, `estado`, `alarmas`, `historico`). This adds ~1–2 s of startup
  overhead per invocation (in-process, no external process).
- CMMS and SCL commands do **not** start the simulator.
- Real `Ollama` is needed only for `scripts/e2e_agent.py`, not for the CLI.
