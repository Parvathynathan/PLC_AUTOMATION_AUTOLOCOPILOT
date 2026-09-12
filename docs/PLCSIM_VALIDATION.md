# PLCSIM Advanced Validation Guide

> Validate the full OPC UA → agent pipeline against a **virtual S7-1500**
> running in S7-PLCSIM Advanced, using the trial of TIA Portal V21.

---

## 1. What this validates

The README keeps an honest **HYPOTHESIS** row: *"The same OPC UA client works
against a real S7-1500 with the same tag configuration"*. This guide closes it
— as far as a **software PLC** can.

PLCSIM Advanced is not an emulator of the protocol: it runs the **same native
OPC UA server** that an S7-1500 CPU runs (the SIMATIC OPC UA server runtime).
When you load an S7-1500 project and start PLCSIM Advanced in TCP/IP mode, it
publishes the project's tag table over OPC UA on port 4840, exactly like the
physical controller would.

Concretely, this validation demonstrates:

1. **(a)** The repo's `OpcUaClient` connects to a Siemens PLC server (virtual)
   and reads tags with `quality == 1` — the transport path from `PLC_ENDPOINT`
   down to the tag table works with zero code changes.
2. **(b)** The local ReAct agent (Ollama + MCP tools) completes the
   **read → diagnose** loop against that endpoint: it decides to call
   `leer_tags`, receives real values, and answers with HECHOS/HIPÓTESIS.

What it does **not** validate: physical hardware behaviour (wiring, I/O,
faults), and the Layer 2 compile loop (SCL → TIA Portal Openness → PLCSIM).
Those remain separated next steps — see sections [6](#6-expected-outcome--honest-limits)
and `docs/TIA_OPENNESS_GUIDE.md`.

---

## 2. Requirements

| Item | Requirement |
|------|-------------|
| Host OS | **Windows 10/11 Pro** (TIA Portal and PLCSIM Advanced are Windows-only) |
| TIA Portal | **V21 trial** (full functionality, 21 days) — choose to install PLCSIM Advanced during setup |
| PLCSIM | **S7-PLCSIM Advanced** (from the TIA V21 installer) |
| Disk | ~20 GB free (TIA + PLCSIM + trial data) |
| Siemens account | A Siemens ID on <https://support.industry.siemens.com> with an activated trial license (register *before* the install day; activation can take a few hours) |
| Agent host | Linux/WSL2 (or Docker) with network reachability to the Windows machine — same subnet, or a port-forward for `4840/tcp` |
| LLM | Ollama with `qwen2.5-coder:7b` reachable from the agent process (e.g. `OLLAMA_HOST=ollama:11434` inside the Docker network) |

> **Trial licensing note.** The 21-day trial covers TIA Portal Professional and
> PLCSIM Advanced. The OPC UA server runtime inside PLCSIM Advanced is part of
> the trial — no extra SIMATIC license key is required for this validation
> (unlike a physical S7-1500, see `docs/REAL_PLC_GUIDE.md`).

---

## 3. Setup on Windows

### (a) Install TIA Portal V21 (trial)

1. Log in to your Siemens ID on <https://support.industry.siemens.com>.
2. Download the **TIA Portal V21 trial** (includes PLCSIM Advanced as an
   optional component).
3. Run the installer and, on the component selection screen, tick
   **S7-PLCSIM Advanced** (do not take the default without it).
4. Complete the install and start **PLCSIM Advanced** once to confirm it
   shows a green "Ready" status.

### (b) Configure PLCSIM Advanced — TCP/IP mode

PLCSIM Advanced connects to your PC through a virtual network adapter. It
supports **Softbus** (Siemens-internal, not routable) and **TCP/IP** (real
network socket). This repo needs **TCP/IP**.

1. Open PLCSIM Advanced → **Settings** → *Network*.
2. Select **TCP/IP mode**:
   - *Single Adapter* → pick your physical/virtual Ethernet adapter (e.g.
     "PLCSIM Virtual Eth Adapter", or your normal Wi-Fi/Ethernet if the
     virtual adapter is not present).
   - *Multiple Adapter* → a list of adapters; each instance binds to one.
3. Note the **IP address** PLCSIM Advanced reports for the instance — that is
   the `<host>` you will connect to from Linux.

### (c) Create / load the S7-1500 project with the tag table

In TIA Portal, create (or keep open) an S7-1500 project — CPU any
`151x` generation. The tag table **must match the repo's tag names**:

| Tag name | Unit | Machine |
|----------|------|---------|
| `motor.vibracion_Hz` | Hz | motor |
| `motor.temp_C` | °C | motor |
| `motor.rpm` | rpm | motor |
| `motor.corriente_A` | A | motor |
| `bomba.presion_bar` | bar | bomba |
| `bomba.caudal_m3h` | m3/h | bomba |
| `bomba.temp_C` | °C | bomba |
| `cinta.velocidad_mps` | m/s | cinta |
| `cinta.tension_N` | N | cinta |
| `cinta.horas_operacion` | h | cinta |

> Tag names must match the repo exactly (`ns=2;s=<machine>.<tag>`); the
> monitor/alarm layer (`leer_alarmas`) uses these canonical names. Tag units
> follow the simulator contract.

The minimum set for `scripts/e2e_plcsim.py` is `motor.temp_C` and
`bomba.presion_bar`; the full table lets you exercise the other MCP tools
(`leer_alarmas`, `historial_sensores`) later. **The names must be exact** —
the client addresses tags by `ns=2;s=<machine>.<tag>`, so a typo in TIA
produces a `TagReadError` (the agent reports "sin datos fiables", it never
invents a value).

`PLC_NAMESPACE` only remaps the namespace index (e.g. 2 → 3); it never
renames tags. If you want different tag names, export the canonical list and
create the TIA data block with those exact names.

### (d) Namespace `ns=2`

The repo reads tags at `ns=2;s=motor.temp_C`, …. In PLCSIM Advanced the OPC
UA namespace index of your PLC data is **2 by default** for the standard
"Data Blocks / Tag table" namespace. If your loaded project exposes the tags
under a different index:

- Browse the server (UaExpert or `python3 scripts/cli.py tags motor`) and read
  the NodeId shown for `motor.temp_C`.
- Set `PLC_NAMESPACE` (a.k.a. `OPCUA_NS`) to that index:
  `PLC_NAMESPACE=5 PLC_USE_SIMULATOR=false ... python3 scripts/cli.py tags motor`.

### (e) Start PLCSIM

1. In PLCSIM Advanced click **Start** for the virtual S7-1500 instance.
2. Back in TIA Portal, **load** the project into the started instance
   (the standard "Download to device" flow, target = the PLCSIM instance).
3. Confirm PLCSIM Advanced shows the instance **RUN** (or RUN-P) and the OPC
   UA server as **running** in its diagnostics panel.

### (f) Verify the server listens on 4840

On the Windows machine:

```
netstat -an | findstr 4840
```

Expect a `LISTENING` line on `0.0.0.0:4840` (or the selected adapter IP).
PLCSIM Advanced's instance panel also shows the endpoint string
(`opc.tcp://<IP>:4840`).

---

## 4. Verify OPC UA from the repo

From WSL2 (Linux side), first reachability + a single tag read:

```bash
PLC_USE_SIMULATOR=false PLC_ENDPOINT=opc.tcp://<IP_WINDOWS>:4840 \
    PYTHONPATH=src python3 -c "
import asyncio
from plc_ai.mcp.server import PlcMcpServer

async def probe():
    async with PlcMcpServer(
        endpoint='opc.tcp://<IP_WINDOWS>:4840', use_simulator=False
    ) as server:
        res = await server.call_tool('leer_estado', {})
        text = res.content[0].text
        print(text)
        res = await server.call_tool('leer_tags', {'tags': ['motor.temp_C']})
        print(res.content[0].text)

asyncio.run(probe())
"
```

Expected output shape:

```json
{"plc": "opc.tcp://192.168.x.x:4840", "mode": "OPCUA", "last_scan_ms": 1000.0, "uptime_s": 5.2}
{"tags": [{"name": "motor.temp_C", "value": 62.5, "unit": "°C", "timestamp": "...", "quality": 1}]}
```

`mode: "OPCUA"` means the server connected to a **real external endpoint**
(no bundled simulator). `quality: 1` means the tag value is good.

Alternatively use the CLI:

```bash
PLC_USE_SIMULATOR=false PLC_ENDPOINT=opc.tcp://<IP_WINDOWS>:4840 \
    python3 scripts/cli.py estado
PLC_USE_SIMULATOR=false PLC_ENDPOINT=opc.tcp://<IP_WINDOWS>:4840 \
    python3 scripts/cli.py tags motor.temp_C
```

### Reaching the Windows IP from WSL2

WSL2 runs behind a NAT. `opc.tcp://<IP_WINDOWS>:4840` works if:

- The Windows firewall allows inbound `4840/tcp`. Add a rule (elevated
  PowerShell):
  ```powershell
  netsh advfirewall firewall add rule name="OPC UA 4840" dir=in action=allow protocol=TCP localport=4840
  ```
- You use the LAN IP of the Windows machine (e.g. `192.168.x.x`), **not**
  `localhost`. From WSL2, `localhost` reaches WSL2's own loopback — the
  Windows host is reached via its LAN IP on the shared network.
- The Windows network profile is *Private* (or the rule explicitly allows
  *Public*), otherwise Windows drops the inbound connection silently.

If the machines are on different VLANs/subnets, add a port-forward on the
Windows side (`netsh interface portproxy add v4tov4 listenport=4840
listenaddress=0.0.0.0 connectport=4840 connectaddress=<PLCSIM_IP>`) or
route through the management NIC.

---

## 5. Run the full agent

```bash
PLC_USE_SIMULATOR=false PLC_ENDPOINT=opc.tcp://<IP_WINDOWS>:4840 \
    OLLAMA_HOST=ollama:11434 OLLAMA_MODEL=qwen2.5-coder:7b \
    PYTHONPATH=src python3 scripts/e2e_plcsim.py
```

(`OLLAMA_HOST=ollama:11434` applies inside the Docker network where Ollama
lives; from a host with Ollama on localhost use `OLLAMA_HOST=localhost:11434`
instead.)

What the script does:

1. Connects the OPC UA client to PLCSIM Advanced with `use_simulator=false`
   (no bundled simulator is started).
2. Runs one **read-only** ReAct task: *"Lee la temperatura del motor
   (motor.temp_C) y la presion de la bomba (bomba.presion_bar) del PLC.
   Indica si hay riesgo."*
3. Prints every thought/action/observation step, the final answer, and an
   `=== OPC UA CONNECTION ===` summary (endpoint, mode, tags read with
   quality).

If the endpoint is not reachable the script exits with code **2** and the
message `PLCSIM Advanced not reachable at <endpoint>. Is PLCSIM Advanced
running with TCP/IP mode? (exit 2)` — it never hangs or loops.

The agent is **read-only** here: it only calls `leer_tags`/`leer_estado`.
No work order is generated (`crear_orden_trabajo` is a JSON file on the
agent host anyway) and nothing is ever written to the virtual PLC.

---

## 6. Expected outcome & honest limits

### What counts as success

| Check | Criterion |
|-------|-----------|
| Connection | `leer_estado` returns `mode: "OPCUA"`, `plc: opc.tcp://<IP>:4840` |
| Tag reads | `motor.temp_C` and `bomba.presion_bar` return `quality == 1` with plausible magnitudes (°C, bar) |
| Agent loop | The trace shows at least one `thought → leer_tags → observation` cycle, then a final answer |
| Answer format | The final answer separates **HECHOS** (readings) from **HIPÓTESIS** (risk assessment) and does **not** invent values for tags it did not read |
| No downloads | The trace contains no write/compile action; SCL generation (Layer 2) is out of scope for this run |

### What this does NOT validate

- **Physical S7-1500 hardware** — PLCSIM Advanced is a software controller.
  Real-world behaviour (wiring, PROFINET I/O, field faults, licensing) is not
  exercised.
- **SCL compilation in TIA** — compiling the generated SCL through TIA Portal
  Openness is the *next* step, on Windows, via the bridge described in
  `docs/TIA_OPENNESS_GUIDE.md`. Until then, Layer 2 ends at the structural
  validator (as documented in the README).
- **Alarm thresholds against your engineering values** — the repo ships demo
  thresholds (`ALARM_THRESHOLDS` in `src/plc_ai/mcp/server.py`); your plant
  values will differ.

### Updating the README after a successful run

1. Open `README.md` → *Facts / Hypotheses / Estimates*.
2. Move the row
   *"The same OPC UA client works against a real S7-1500 with the same tag
   configuration"* from **HYPOTHESIS** to **FACT**, with evidence:
   `PLCSIM Advanced virtual S7-1500, TCP/IP mode, <YYYY-MM-DD>, quality=1 reads
   via scripts/e2e_plcsim.py (see docs/PLCSIM_VALIDATION.md)`.
3. Keep the claim precise: **virtual** controller, not physical hardware.
4. Optionally add a line to the *Roadmap* marking the PLCSIM validation done
   and the physical PLC + Openness compile as remaining.

---

## 7. Troubleshooting

| Error / symptom | Cause | Fix |
|-----------------|-------|-----|
| `PLCSIM Advanced not reachable at opc.tcp://<ip>:4840` (exit 2) | Endpoint unreachable from the agent host | Check PLCSIM is **Started** (instance panel), netstat shows `4840 LISTENING`, Windows firewall allows inbound 4840 (add rule, section 4), and you are using the Windows LAN IP (not `localhost`) |
| Connection refused / timeout from WSL2 | Windows firewall drops inbound; or wrong IP (NAT) | `netsh advfirewall firewall add rule ... localport=4840`; use the LAN IP; set network profile to *Private*; or port-forward |
| `failed to read tag 'motor.temp_C' ... BadNodeIdUnknown` | Tag name mismatch | The TIA tag table name must be exactly `motor.temp_C` (`ns=2;s=motor.temp_C`); check with `scripts/cli.py tags motor` |
| Tags exist but `quality: 0` / "sin datos fiables" | Tag not written yet / server uncertain | Confirm the instance is RUN and the project is loaded; write sane values from TIA (watch table) |
| Reading works with the wrong namespace (`ns=3...` in UaExpert) | Project exposes tags in a different namespace index | Set `PLC_NAMESPACE=<index>` (default 2) and retry |
| PLCSIM Advanced instance will not start | TIA trial not activated; instance already running | Activate the 21-day trial license; close other instances first |
| Only Softbus mode available | PLCSIM Advanced configured for virtual internal network | Change *Network* setting to **TCP/IP** (Single/Multiple Adapter) and restart the instance |
| OPC UA server "stopped" in the instance panel | OPC UA disabled for the project | Re-check the CPU OPC UA activation (TIA → PLC properties → Protection & Security); load the hardware config again |
| Agent answers without reading tags | LLM decided a final answer directly | Rerun (`AGENT_MAX_STEPS` ≥ 4); the task text prompts a read first; if persistent, check `OLLAMA_MODEL` quality |

---

## Related documentation

- `scripts/e2e_plcsim.py` — the validation runner (this flow, executable).
- `docs/REAL_PLC_GUIDE.md` — same client against a **physical** S7-1500
  (license, firmware, firewall checklist).
- `docs/TIA_OPENNESS_GUIDE.md` — the compile loop (SCL → Openness → PLCSIM),
  the optional next step on Windows.
- `docs/DECISIONS.md` — ADR-001 (transport identity), ADR-003 (quality model).