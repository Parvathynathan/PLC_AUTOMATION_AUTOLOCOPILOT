# TIA Portal Openness Integration Guide

> **Status:** Documentation + optional bridge client (Phase 6).
> The Openness API runs on **Windows only** (TIA Portal is a Windows
> application). This repository ships a Python HTTP client
> (`plc_ai.openness.bridge_client`) that talks to an Openness adapter you
> deploy on a Windows machine. No .NET code lives in this repo — the
> adapter is your own thin service around the Openness API.

---

## 1. What is the Openness API?

**Siemens.Engineering.dll** is TIA Portal's official automation interface
("Openness"): a .NET API that lets external applications

- open/manage TIA Portal projects,
- create and modify PLC blocks (FBs, FCs, OBs, DBs),
- **import SCL source text into a block**,
- compile the whole project programmatically,
- read compile diagnostics (errors/warnings with line numbers).

Recommended version: **TIA Portal V20 (stable)**. V21 exists but requires
recompiling V17–V20 Openness applications (breaking API changes on the
`Openness.Models` surface). Target your adapter at V20 unless you have a
specific push to V21.

### Licensing requirements

- A licensed **TIA Portal Professional/Step 7** installation.
- Since V18, Openness throws `LicenseNotFoundException` when the process
  cannot obtain a TIA license — the license must be valid in the Windows
  session running the adapter (floating licenses via SIMATIC License
  Manager work; beware unleashed license servers).
- **OPC UA server runtime** (SIMATIC OPC UA server runtime licence) is a
  separate product needed for the *read path* (real PLC via OPC UA, see
  `REAL_PLC_GUIDE.md`). It is not needed for the Openness *write/compile
  path* if your machine is directly attached to the PLC network.

---

## 2. Why not run it in WSL2 / Linux?

TIA Portal is a Windows application; `Siemens.Engineering.dll` is a .NET
assembly bound to Windows (COM interop, GUI shells, license manager
services). Openness cannot run under WSL2 or in a Linux Docker container.

The integration pattern used here:

```
┌────────────────────────────────────────────────────────────┐
│  Linux / Docker (this repo)                                │
│  plc-ai-agent  ── HTTP/JSON ──────────────────────────┐   │
└────────────────────────────────────────────────────────┼───┘
                                                         ▼
┌────────────────────────────────────────────────────────────────────┐
│  Windows machine (dedicated service account)                       │
│  Openness adapter (.NET)  ──>  TIA Portal Openness API             │
│                                        │                           │
│                                        └──> compile + PLCSIM/S7    │
└────────────────────────────────────────────────────────────────────┘
```

The adapter is a small REST/HTTP service (any framework: ASP.NET Core,
FastCGI, even a console app) that maps HTTP calls to Openness calls. The
community-proven pattern is covered by precedents such as
[renanlido/tia-openness](https://github.com/renanlido/tia-openness)
(open source HTTP + MCP bridge) and the commercial T-IA Connect — both
validate exactly this approach.

### Windows prerequisites

| Requirement | Notes |
|-------------|-------|
| TIA Portal (V20 recommended) | Licensed, installed on the adapter machine |
| .NET Framework 4.8+ / .NET 6+ | Depending on your adapter runtime |
| SIMATIC License Manager | To acquire the TIA license for the adapter process |
| S7-PLCSIM Advanced (optional) | For simulation tests before touching real HW |
| Admin rights for the TIA process | Openness needs elevation in most setups |

---

## 3. Integration flow with this project

```
generate_scl()  ──>  SCL text (this repo)
        │
        ▼
Openness adapter (HTTP)  ──>  create block ``<name>.scl`` in TIA project
        │                           │
        ▼                           ▼
compile project            diagnostics (errors/warnings)
        │
        ▼
S7-PLCSIM Advanced  ──>  run a full simulation cycle
        │
        ▼
HUMAN APPROVAL  ──>  maintenance window  ──>  download to S7-1500
```

1. **Generate** SCL with `generar_scl` (templates), or write your own.
2. **Validate** structurally with `validar_scl` (this repo, Phase 4).
3. **Send** to the Openness adapter:
   `OpennessBridgeClient.enviar_scl_para_compilar(scl, "FB_X")`.
4. **Compile diagnostics** come back as JSON; fix the SCL and resend as
   needed.
5. **Simulate** on S7-PLCSIM Advanced before any hardware contact.
6. **Human review** — the operator/engineer approves the tested block.
7. **Maintenance window** — download to the real PLC.

The bridge client in this repo (`src/plc_ai/openness/bridge_client.py`) is
a thin, optional HTTP client: no SCL is ever sent anywhere unless you
configure `OPENNESS_BASE_URL` pointing at your adapter.

---

## 4. Security section — READ THIS FIRST

- **NEVER automatically download to a production PLC.** This project's
  philosophy is a *human review gate* (see `docs/DECISIONS.md`, ADR-015):
  the agent proposes SCL, the human approves, the human (or an operator
  under a maintenance procedure) downloads.
- **Maintenance window required.** Downloads to a running process plant
  happen in a scheduled window with the line stopped or in safe state.
- **Dedicated least-privilege account.** Run the Openness adapter under a
  dedicated Windows service account with *minimum* rights: local admin on
  the TIA machine is acceptable for the Openness process, but do NOT use a
  domain admin account. Keep the account out of the domain admins group.
- **Network isolation.** Bind the adapter to a private interface
  (e.g. `127.0.0.1` or a dedicated management VLAN). Do NOT expose it to
  the plant network or the internet without an authenticated gateway.
- **No secrets in code.** `OPENNESS_BASE_URL` is read from the
  environment. Tokens/certs live in your secret manager, never in this
  repo.
- **Audit trail.** Log every compile/download request with the operator
  id, timestamp and resulting diagnostics. This matches CMMS practice
  (work orders, ADR-012).

### Why local beats the official SaaS here

Siemens offers **Eigen Engineering Agent** (their official SaaS for such
automation). It is a legit product, but its terms **explicitly prohibit
running bots/scripts** through the service. Our local adapter has no such
restriction: you own the Windows machine, the license, and the pipeline.

---

## 5. Adapter API contract (HTTP/JSON)

These are the endpoints the bridge client expects. Implement them in your
adapter (the shape is deliberately minimal):

| Endpoint | Method | Request | Response |
|----------|--------|---------|----------|
| `/health` | GET | — | `{"ok": true, "version": "..."}` |
| `/compile` | POST | `{"scl": "...", "block_name": "FB_X", "project": "..."}` | `{"ok": true, "block_name": "FB_X", "diagnostics": []}` |
| `/status/{id}` | GET | — | `{"ok": true, "status": "pending"\|"done"\|"error", "message": "..."}` |
| `/blocks?project=...` | GET | — | `{"ok": true, "blocks": ["FB_X", "FC_Y"]}` |

All endpoints that can fail return `{"ok": false, "error": "<reason>"}`.

### Minimum adapter responsibilities

1. On `/compile`: open project (or fail cleanly if TIA is busy), create the
   block from SCL, compile, return diagnostics. **Never auto-download.**
2. Serialise access: TIA Portal is single-user per project. Queue requests.
3. Timeouts: compilation can take minutes on big projects; use
   asynchronous status endpoints rather than blocking HTTP.

---

## 6. References

- Official Openness API docs: <https://docs.tia.siemens.cloud/>
  (Siemens TIA Portal Openness documentation portal)
- Siemens Eigen Engineering Agent — official SaaS (note the **no
  bots/scripts** clause vs. our local adapter)
- Community reference pattern: <https://github.com/renanlido/tia-openness>
  (open-source HTTP + MCP bridge)
- Siemens ID / Article: "Openness API Downloads and Licensing" (check your
  local Siemens support portal for the current document)

---

## 7. Quick start on Windows (adapter side)

```powershell
# 1. Install TIA Portal V20 + SIMATIC License Manager, activate license.
# 2. Create a .NET console app referencing Siemens.Engineering.dll (v20).
# 3. Implement the /compile endpoint:
#      - new TiaPortal(openExclusive: false)
#      - project = tia.Projects.Open(projectPath)
#      - block = project.PlcSoftware.Blocks.CreateBlockFrom<...>()
#      - import the SCL source text
#      - project.Compile()  -> collect IList<CompilationResult>
# 4. Run the adapter, set OPENNESS_BASE_URL on the Linux agent side.
```

This repo does not ship the .NET adapter (nothing to test here without
TIA); the contract above makes it a small, well-defined implementation.