# Connecting to a Real S7-1500 (OPC UA)

> **Status:** Documentation (Phase 6). The simulator used throughout the
> repo is a faithful stand-in for this path — same NodeId scheme, same
> unit lookup, same timeouts. This guide covers what changes when you
> point `PLC_ENDPOINT` at a real S7-1500.

---

## 1. Prerequisites

| Item | Requirement |
|------|-------------|
| PLC | Siemens S7-1500 (any CPU with **firmware ≥ 2.0**) |
| OPC UA | Built-in OPC UA server on the CPU, **enabled in TIA Portal** |
| License | **SIMATIC OPC UA server runtime** license on the CPU (check your
  CPU's licence: some ship it, many need the license key) |
| Port | **4840/tcp** (OPC UA binary protocol) |
| Network | CPU and client on the same routable network; firewall permits 4840 |

### Enabling OPC UA in TIA Portal

1. Open the PLC properties → **Protection & Security**.
2. **Activate** "OPC UA" (server) checkbox.
3. Add the client's IP/subnet to the access list ("Permit access with
   PUT/GET communication" is separate — the OPC UA server has its own
   access list).
4. (Optional) set a **security policy**: Basic256Sha256 + user
   authentication (`opc.tcp://<ip>:4840` with user/password) instead of
   None/Anonymous.
5. Compile and download the hardware configuration.
6. Check CPU diagnostics: OPC UA server must show *running*.

> **Firmware note.** S7-1500 supports OPC UA natively (no external
> gateway). S7-1200 has limited OPC UA support (server, subset);
> S7-300/400 need an external OPC UA server/gateway — out of scope.

---

## 2. What the client needs (this repo)

The repo's `OpcUaClient` already implements the transport:

```
OPC UA client (asyncua)
   │  opc.tcp://<plc-ip>:4840   (ns=2 by default)
   ▼
S7-1500 OPC UA server
   │  NodeId scheme:  ns=2;s=<machine>.<tag>
   ▼
Real tags
```

### NodeId scheme — read tags

The simulator publishes tags at `ns=2;s=motor.temp_C` and so on. On a
real PLC you create the same names in the **tag table**. To map a real
tag to a NodeId:

- If your tag table has `motor.temp_C` in namespace index 2, the client
  finds it with **zero changes**: `ns=2;s=motor.temp_C`.
- If your tags live in a different namespace, set `PLC_NAMESPACE`
  (default 2).
- Alternative: browse the server namespace with a UaExpert / any OPC UA
  client, read the NodeId shown for each tag, and set `NS` to match.

### Configuration

| Env var | Value for real PLC |
|---------|--------------------|
| `PLC_ENDPOINT` | `opc.tcp://192.168.0.1:4840` (your PLC IP) |
| `PLC_NAMESPACE` | namespace index of your tags (default 2) |
| `PLC_USE_SIMULATOR` | `false` (do NOT start the bundled simulator) |
| `HIST_DATA_DIR` | local history dir (the agent's own recording) |
| `OT_DIR` | work order dir (unchanged) |

Example:

```bash
export PLC_ENDPOINT="opc.tcp://192.168.0.1:4840"
export PLC_NAMESPACE=2
export PLC_USE_SIMULATOR=false
python3 scripts/cli.py tags motor
```

---

## 3. Reading values (the contract)

Each reading carries `{name, value, unit, timestamp, quality}`.

- **quality = 1 only** = value is usable (ADR-003). The alarm layer and the
  agent only trust `quality == 1`.
- Unit comes from the OPC UA *Description* attribute, exactly where the
  simulator publishes it. If your PLC tag table does not set descriptions,
  units will be empty strings — the alarm thresholds still work (they key
  on tag names, not units).

### Timeouts

- Connect: **2 s** (a dead/blocked PLC fails fast, never hangs the agent).
- Read: **1 s per tag** (per `asyncua` timeout); a timeout raises
  `TagReadError` with the tag name — never a silent `None`.

---

## 4. Firewall & network

- **PLC side:** ensure the OPC UA server is in the CPU's access list
  (TIA Portal → PLC properties → Protection & Security → OPC UA).
- **Client side (Windows host/VLAN):** allow outbound 4840/TCP. If you run
  the agent in Docker/WSL2 behind NAT, the OPC UA connection must be
  reachable from the container network — use host networking or a
  dedicated management bridge.
- **Security policy:** prefer `Basic256Sha256` + user/password over
  None/Anonymous. `asyncua` supports secure modes; configuring them on the
  client is a small extension (out of scope for the default demo).

---

## 5. From simulator to production — the delta

| Aspect | Simulator (default) | Real S7-1500 |
|--------|--------------------|--------------|
| Endpoint | `opc.tcp://127.0.0.1:4840` | `opc.tcp://<plc-ip>:4840` |
| NodeIds | `ns=2;s=machine.tag` | same scheme (set `PLC_NAMESPACE` if different) |
| Quality | always 1 | real StatusCode quality (0/1) |
| Tags | 10 fixed (motor/bomba/cinta) | your tag table |
| Alarms | deterministic thresholds | engineering thresholds you define |
| Write | never | never (read-only agent; human gate via Openness) |

The whole agent stack is designed to be **transport-identical**
(simulator or real) — that is the point of Phase 1's ADR-001. Point
`PLC_ENDPOINT` at the real CPU and everything behaves the same, except the
data is now live.

---

## 6. Verification checklist

1. `PLC_USE_SIMULATOR=false`, `PLC_ENDPOINT=opc.tcp://<ip>:4840`.
2. `python3 scripts/cli.py estado` → connected, mode, scan time.
3. `python3 scripts/cli.py tags motor` → real values + quality 1.
4. `python3 scripts/cli.py alarmas` → your threshold policy.
5. Confirm TIA shows the OPC UA server **running** (hardware config must be
   downloaded, license active).
6. Confirm the firewall allows 4840 across the whole path.

---

## 7. Related documentation

- `docs/TIA_OPENNESS_GUIDE.md` — the *write/compile* path (downloads go
  through Openness + human approval, never automatically).
- `docs/DECISIONS.md` — ADR-001 (transport), ADR-003 (quality model),
  ADR-015 (human review gate).
- `README.md` — architecture overview and quickstart.

---

## PLCSIM Advanced validation (virtual S7-1500)

Before touching physical hardware you can validate the **entire OPC UA →
agent path** against a virtual S7-1500 in S7-PLCSIM Advanced (TIA Portal V21
trial): same native OPC UA server, same tag table scheme (`ns=2;s=<machine>.<tag>`),
same port 4840, in TCP/IP mode. This closes — for a software controller — the
README hypothesis that "the same OPC UA client works against a real S7-1500
with the same tag configuration", and it exercises `scripts/e2e_plcsim.py`
(read → diagnose ReAct loop, no simulator started). Physical-hardware items on
this page (firmware, SIMATIC OPC UA license, PLC-side access list) do **not**
apply to PLCSIM Advanced, but the firewall/network and namespace guidance do.

- Step-by-step setup, tag table, verification and troubleshooting:
  [`docs/PLCSIM_VALIDATION.md`](PLCSIM_VALIDATION.md)
- Runner script: `scripts/e2e_plcsim.py` (exits with code 2 and a clear
  message when the endpoint is unreachable).
- What PLCSIM Advanced does **not** cover: physical I/O behaviour and the
  SCL compile loop inside TIA (that goes through the Openness bridge,
  `docs/TIA_OPENNESS_GUIDE.md`).