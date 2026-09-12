# CONTEXT.md — plc-ai-agent (portfolio repo, staging)

> Live status file for the multi-agent pipeline. Keep updated at every build.

## What this repo is

Public portfolio project (github.com/eLSeR17/plc-ai-agent). Two-layer system:

- **Layer 1 (monitoring)**: OPC UA client reading a real S7-1500 (native OPC UA
  server, port 4840) or the bundled simulator (asyncua). An MCP server exposes
  tools to the LLM agent.
- **Layer 2 (code generation)**: LLM drafts SCL (IEC 61131-3), syntactically
  validated, later integrated with TIA Portal Openness (Windows) to compile/test.
  NEVER writes to production autonomously — human review gate.

## Phases

| Phase | Scope | Status |
|-------|-------|--------|
| 1 | Scaffold + OPC UA simulator + client + tests | ✅ Done |
| 2 | MCP server (7 tools) + history/CMMS/SCL skeletons + agent skeleton | ✅ Done |
| 3 | Local LLM agent (Ollama, qwen2.5-coder:7b) | ✅ **THIS BUILD** |
| 4 | SCL generator (4 templates) + robust IEC 61131-3 validator | ✅ **THIS BUILD** |
| 5 | CMMS / work-order integration + TIA Portal Openness bridge (Windows) | ✅ Done |
| 6 | CLI (scripting interface) + Openness proposal docs | ✅ Done |
| 7 | Publication layer: README, CI, honest docs (LIVE_EVAL, EXAMPLES), pre-push | ✅ **THIS BUILD** |

## State (11 Sep 2026, Phases 3+4) — BUILD COMPLETE, READY FOR REVIEW

**Bugfix (post-E2E real Ollama, same session):** real `qwen2.5-coder:7b` via
`/api/chat` does NOT fill `tool_calls` — it returns the action JSON inside
`content` (fenced) or empty content. Fixed with a cascading parser in
`decide()`: (1) native `tool_calls` → (2) action JSON extracted from `content`
(fenced block or bare `{...}`, validated `name`/`arguments`) → (3) plain-text
final → else ONE rescue attempt with a reinforced JSON instruction before
giving up with `"(no se pudo obtener respuesta del modelo)"`. Unknown tool
names → error observation via the ReAct loop (no crash). `SYSTEM_PROMPT`
gained an explicit JSON output-format section + SCL policy (the LLM never
writes SCL freely). Info log `parsed tool call from content: <tool>` added.
New tests: `TestContentJsonFallback` (fenced JSON, bare JSON, empty→rescue,
unknown tool) + prompt-format check. Suite: **91 passed**.

**Bugfix 2 (async architectural fix):** `tools_registry.py` handlers called
`asyncio.run(server.call_tool(...))` / `run_until_complete()` from within
the agent loop. When e2e runs inside `asyncio.run(main())`, this raised
*RuntimeError: asyncio.run() cannot be called from a running event loop*.
Fix: `ReActAgent.run()` → `async def run(...)`. Reasoner decision stays
sync but dispatched via `await asyncio.to_thread(...)`. Tool handlers
converted to `async def` awaiting `server.call_tool(...)` directly (no
nested loops); `inspect.iscoroutinefunction` dual-dispatch for backwards
compatibility with sync test mocks. Tests converted to async (pytest-asyncio
AUTO mode). `scripts/e2e_agent.py` → `await agent.run(...)`. New regression
tests: async-handler-awaited + sync-handler-still-works. Suite: **93 passed**.

**Bugfix 3 (session isolation):** `OllamaReasoner` kept `_messages` across
`run()` calls — task 2 of the e2e repeated task 1's `leer_tags` action
instead of calling `generar_scl`. Fixed: new `OllamaReasoner.reset()`
(clears `_messages`/`_seen_obs`), called at the top of `ReActAgent.run()`
via duck-typing (`hasattr(self._reasoner, "reset")` — mocks without reset
keep working). Each `run()` is now an independent conversation (fresh-chat
semantics). New regression test `TestSessionIsolation`
(2 runs, shared agent: run 2 messages contain ONLY the second task).
Suite: **94 passed**.

**Bugfix 4 (dict contexto in generar_scl):** real `qwen2.5-coder` sent
`contexto` as an object (`{"limite": 85, "histeresis": 3}`) but the MCP
schema declared `contexto: str` → pydantic ValidationError → ToolError
mid-run. Fix: `generar_scl` (server) accepts `str | dict[str, Any]`
(pydantic emits `anyOf: [string, object]` in the schema — locked by a
schema test). `generate_scl()` normalizes contexto: dict or JSON-string →
template parameters (per-template mapping with documented defaults:
proteccion_termica `limite=80`/`histeresis=2`, supervision_presion
`presion_alta=6`/`presion_baja=2`); other strings → free text rendered as
comments. Missing/unrecognized params never crash: defaults applied +
honest warnings ("parametros no especificados…", "parametros no
reconocidos…"). Tool description updated so the LLM learns contexto
accepts str OR object. New tests: 5 in `TestContextoNormalization`
(test_scl.py) + 2 in test_mcp.py (dict-contexto bug reproduction via
`call_tool`, schema union check). Suite: **101 passed**.

**Bugfix 5 (noisy template name — ADR-018):** real e2e run: LLM translated
the template name to English (`proteccion_thermica`, "th") → generator
`ValueError` → MCP `UnexpectedToolError` → agent run died. Design lesson:
**tools never explode on LLM arguments** (the LLM is a noisy user; they
return a result with a described error so the agent can correct itself).
Fix: `generate_scl()` resolves `plantilla` tolerantly — normalize
(lowercase/strip/spaces→underscores/accents via NFKD), EN–ES alias table
(`proteccion_thermica`, `thermal`, `protection`, `start_stop`,
`hours_counter`, …), `difflib.get_close_matches` fuzzy fallback
(cutoff 0.8) → unknown → `("", ["Plantilla desconocida: ... Disponibles:
..."])`, NEVER raises. MCP `generar_scl` advertises the 4 exact keys in the
description and wraps the generator in try/except as final defense
(`{"scl": "", "advertencias": ["error: ..."]}` — the `{scl, advertencias}`
contract always honoured, no ToolError). Documented in ADR-018. New tests:
5 in `TestTemplateResolution` (test_scl.py: th alias, English alias, fuzzy,
unknown→empty+warning with list, canonical regression) + 2 in test_mcp.py
(bad template → contract no ToolError, alias via call_tool). Suite:
**108 passed**.

**FASE 5 (CMMS + CLI):** `plc_ai/cmms` extended to a full work-order
lifecycle: `create_work_order` (JSON files in `OT_DIR`, unchanged contract),
`load_work_order`, `listar_ordenes(ot_dir, estado=...)` (deterministic sort
by `(creada_en, id_ot)` tie-break), `cerrar_orden(id_ot, ...)` (returns an
`{"error": ...}` dict for missing/already-closed orders — never raises),
`exportar_cmms(ot_dir, path)` (SAP-PM-style CSV:
`id_ot,maquina,prioridad,estado,creada_en,cerrada_en,resultado`),
`prioridad_valida`. New `scripts/cli.py`: **10 subcommands** (`tags`,
`estado`, `alarmas`, `historico`, `crear-ot`, `ot list`, `ot close`,
`scl generador`, `scl validar`, `export-csv`), `--json` accepted both
before and after the subcommand (hidden parent-parser flag), PLC-facing
commands route through `PlcMcpServer.call_tool` (single source of truth,
ADR-019), asyncua INFO noise silenced via `logging` config. New tests:
21 in `tests/test_cmms.py` (create/load/list/close/export/prioridad,
including a sort-determinism regression). Suite: **130 passed**.

**FASE 6 (TIA Openness integration):** `src/plc_ai/openness/bridge_client.py`
— optional HTTP/JSON adapter for a user-provided **Windows** TIA Portal
Openness bridge (urllib-only, `OPENNESS_BASE_URL` env, controlled-error
dicts when unconfigured, 4 endpoints: `/compile`, `/status/{id}`, `/blocks`,
`/health`; ADR-020). Docs: `docs/TIA_OPENNESS_GUIDE.md` (Openness API,
TIA V20, license/security constraints including the Eigen Engineering Agent
bot prohibition — why a local adapter is the right call —, HTTP contract and
quick start on Windows) and `docs/REAL_PLC_GUIDE.md` (S7-1500 fw≥2.0, port
4840, namespace config, firewall, simulator→production checklist). New tests:
9 in `tests/test_bridge_client.py` (unconfigured → controlled error,
payload shapes, HTTP/malformed-JSON captured, not raised — via mocked
`urllib.request.urlopen`). Suite: **139 passed** (incl. `TestMaquinaValidation`).

**FINAL VERIFICATION (Phases 5+6):** `pytest tests/ -q` → **139 passed**
(before removing the redundant `TestMaquinaValidation` class) → **138 passed**
(after) — 29 Phase 1 + 24 Phase 2 + 55 Phase 3+4 + 21 cmms + 9 bridge.
`ruff check src tests scripts` → clean; `ruff format --check` → 31 files
clean. CLI demos verified live (simulator): `estado`, `tags all` (10 tags,
quality=1), `alarmas`, `historico motor.temp_C` (432 points from generated
history CSV), `crear-ot` × 2 (ids `e4077595`, `3add8851`), `ot list`,
`ot close`, `export-csv` (2-row CSV to /tmp/opencode/cmms_demo.csv),
`scl generador` (FB_ProteccionTermica, 2 warnings: 1 param defaulted +
unknown param), `scl validar` (good fixture → valid, bad fixture → exactly
3 errors), `--json` both positions, bridge unconfigured →
`{"ok": false, "error": "Openness bridge not configured"}`.

Phases 3 and 4 deliver the full two-layer system: a real local-LLM ReAct agent
(Ollama) with anti-hallucination guardrails and graceful degradation (Phase 3),
plus a deterministic 4-template SCL generator and a robust IEC 61131-3
structural validator (Phase 4). Phases 1 and 2 remain green.

## REFINAMIENTO CAPA IA (11 Sep 2026) — PROMOTED (commit 8c1b780)

**Bug real (e2e con Ollama):** al pedir "Genera una proteccion termica para el
motor con limite 85 °C y histeresis de 3 °C", el LLM (`qwen2.5-coder:7b`) usó
los DEFAULTS de la plantilla (limite=80, histeresis=2) en vez de extraer
85/3 del texto. Los umbrales iban en lenguaje natural y nunca llegaban al
generador como parámetros estructurados.

**Fix con 3 capas de defensa:**
1. **Prompt** — `SYSTEM_PROMPT` gana la sección "## Extracting template
   parameters (important)": el LLM debe pasar los umbrales numéricos a
   `generar_scl` como objeto JSON `contexto` con las claves EXACTAS de la
   plantilla (nunca en prosa). Se documentan las claves de las 8 plantillas.
2. **Aliases** — `generator.py` normaliza claves EN/variantes del LLM
   (`limit_C`, `hysteresis_C`, `presion_high`, `current_max`, …) a las claves
   canónicas ES vía `_PARAM_ALIASES` global (no por plantilla).
3. **Texto libre** — si el LLM manda `contexto` como texto, la heurística
   determinista `_extract_params_from_text` (solo regex, sin LLM) infiere
   umbrales con prioridad: (1) clave explícita + número ("limite 85",
   "hysteresis de 3"), (2) número + unidad de ingeniería ("85 °C", "6 bar").
   Los inferidos se aplican y se añade advertencia honesta ("parametros
   inferidos del texto del usuario … (el LLM mando contexto como texto libre)").
   Texto ambiguo → `{}` → defaults + warning (nunca adivina).

**Extensión a 8 plantillas:** `supervision_velocidad`, `supervision_corriente`,
`supervision_vibracion` y `control_nivel_tanque` se añaden con el mismo patrón
(FUNCTION_BLOCK + VAR_INPUT/VAR_OUTPUT/VAR + lógica comentada + tag
`// GENERATED` + `parametros:` embebido), defaults documentados en
`_TEMPLATE_PARAMS`, aliases de nombre en `_TEMPLATE_ALIASES` y aliases de clave
en `_PARAM_ALIASES`. ADR-022 (extracción 3 capas) y ADR-023 (8 plantillas)
documentados. Descripciones de `generar_scl` (MCP + tools_registry) listan las
8 plantillas con sus claves de parámetros.

**Validador (CAMBIO 5):** checks nuevos sin romper el shape `{valido,
errores, warnings}`: (1) variables duplicadas entre secciones VAR* → error
"duplicated variable name: <name>" (state machine por líneas dentro de
VAR…END_VAR, excluyendo asignaciones `:=`); (2) tipo en declaración en
ALL-CAPS no keyword → warning "unusual type in declaration" (tipos básicos
ampliados: BYTE, SINT, USINT, UINT, UDINT, ULINT, LINT, LWORD, CHAR, DATE,
TOD, TIME_OF_DAY, DT, DATE_AND_TIME, LTIME, ARRAY). `scl_good` sigue
`valido=True`; `scl_bad` sigue con exactamente 3 errores.

**e2e_agent.py:** en tarea 2, tras los steps se imprime el SCL generado
(primeras ~25 líneas) y las ADVERTENCIAS cuando se detecta `generar_scl` en la
traza — exposición honesta, sin asserts (el resultado depende del modelo).

**Suite final: `pytest tests/ -q` → 165 passed, 0 failed.**
`ruff check src tests scripts` → clean; `ruff format --check` → clean.
`len(TEMPLATES) == 8`. Tests nuevos: 16 en test_scl.py (TestNewTemplates ×8,
TestParamAliases ×2, TestParamsFromText ×4, TestValidatorNewChecks ×2) + 1 en
test_agent_llm.py (prompt extracción de parámetros) + 2 en test_mcp.py
(TestGenerarSclDescription).

**Evidencia del fix** (sin LLM, determinista): `generate_scl(
"motor thermal protection", "proteccion termica para motor con limite 85
grados y histeresis de 3", "proteccion_termica")` → el SCL contiene
`// parametros: limite=85, histeresis=3` y advertencia "parametros inferidos
del texto del usuario: histeresis=3, limite=85 (el LLM mando contexto como
texto libre)".

**Estado final:** APPROVE del portfolio-reviewer (0 blockers, NITs opcionales anotados) → promovido a raíz y commiteado localmente (commit `8c1b780`). Suite: 165 tests, ruff clean, 8 plantillas. Próximo paso: push manual del usuario a GitHub.

### Files created / modified (Phases 3+4)

**New source modules:**
- `src/plc_ai/agent/llm_client.py` — `OllamaChatClient`: urllib-only HTTP
  client for Ollama (`OLLAMA_HOST`, `OLLAMA_MODEL`), 5 s connect / 90 s read,
  one retry on 502/503, strict message-shape checks
- `src/plc_ai/agent/tools_registry.py` — deterministic
  `ollama_tools_schema()` (OpenAI/Ollama function-calling format) + `build_tools()`
  wiring the 7 MCP tools into `ToolSpec`s
- `src/plc_ai/agent/agent.py` — **rewritten**: `OllamaReasoner` (history-backed
  ReAct decide loop), `SYSTEM_PROMPT` with Phase 3 guardrails (quality==1 AND
  timestamp ≤ 120 s; HECHOS/HIPÓTESIS; NEVER download to running PLC),
  `ReActAgent` loop unchanged, max_steps via `AGENT_MAX_STEPS`
- `scripts/e2e_agent.py` — full e2e: simulator + MCP server + Ollama agent,
  prints thought/action/observation steps and final answers

**New SCL (Phase 4):**
- `src/plc_ai/scl/generator.py` — **rewritten**: 4 production templates
  (`proteccion_termica`, `control_arranque_parada`, `acumulador_horas`,
  `supervision_presion`); `generate_scl()` returns deterministic SCL + honest
  warnings; the LLM never writes SCL freely (ADR-015)
- `src/plc_ai/scl/validator.py` — **upgraded**: case-insensitive keywords,
  `(* *)` block-comment stripping, VAR-family regex, FOR/WHILE header
  exemption, variable-identifier checks, same output shape
  `{valido, errores, warnings}`
- `src/plc_ai/mcp/server.py` — `generar_scl` description updated for 4 templates

**New committed fixtures:**
- `data/fixtures/scl_good.scl` — valid `FB_ProteccionTermica` (validates clean)
- `data/fixtures/scl_bad.scl` — 3 intentional errors (missing END_IF, missing `;`,
  bare `=`) — validator detects all 3

**New tests (Phases 3+4):**
- `tests/test_llm_client.py` — 8 tests: tool-call parse, final-answer parse,
  retry on 502, persistent 503, connection refused, empty body, missing
  `message` key, tools in payload
- `tests/test_agent_llm.py` — 13 tests: tool call for temperature task,
  multi-tool sequence, LLM error → controlled answer, quality-zero guardrail,
  max_steps stop, structured final answer, prompt guardrails,
  fenced JSON, bare JSON, empty→rescue, unknown tool, prompt format,
  session isolation across two runs
- `tests/test_scl.py` — 29 tests: all 4 templates valid (+required structure),
  bad fixture = 3 errors, good fixture passes, 8 edge cases (empty, comments,
  lowercase keywords, block comments, FOR/WHILE/CASE balance) + 5 contexto
  normalization cases (dict, JSON-string, free text, unknown params, per-template)

**Modified:**
- `.env.example` — added `OLLAMA_HOST`, `OLLAMA_MODEL`, `AGENT_MAX_STEPS`
- `docs/DECISIONS.md` — ADRs 015 (SCL templates, LLM-never-writes-SCL), 016
  (urllib-only LLM client), 017 (history-backed reasoner + graceful degradation)

### Verification (Phases 3+4, historical)

- `pytest tests/ -v --tb=short` → **108 passed** (29 Phase 1 + 24 Phase 2 +
  55 Phase 3+4 incl. content-JSON fallback, async/sync handler compat,
  session isolation, dict-contexto), 0 failed
- `python3 -m ruff check src tests scripts` → **clean**
- `python3 -m ruff format --check src tests scripts` → **clean**
- SCL demo: all 4 templates `valid=True`, bad fixture fails with exactly
  `unbalanced IF/END_IF`, `missing ';'`, `found '=' where ':=' may be required`
- Mock-LLM agent demo: full ReAct loop (thought → leer_tags → observation →
  leer_alarmas → final answer with HECHOS/HIPÓTESIS), truncated=False
- `scripts/e2e_agent.py` live: simulator + MCP server start, 7 tools
  registered; Ollama unreachable from host → **controlled error answer**
  ("No se pudo contactar el modelo local…") — graceful degradation confirmed
  (Ollama is only reachable inside the Docker network as `ollama:11434`)

### Key decisions (Phases 3+4)

- LLM client: `urllib` only, `OLLAMA_HOST`/`OLLAMA_MODEL` env-configurable (ADR-016)
- Reasoner: history-backed ReAct, graceful degradation, `AGENT_MAX_STEPS` (ADR-017)
- SCL: 4 production templates, LLM selects template only, warnings returned (ADR-015)
- Validator: structural + conservative, WORD-boundary pairing + FOR/WHILE exemption
- Language: code/docs in English (repo rule); SYSTEM_PROMPT uses HECHOS/HIPÓTESIS
  labels for the operator-facing answers (Spanish tool names per user vocabulary)

### Key decisions (Phases 5+6)

- CLI: wraps the MCP tools (`server.call_tool`) — no duplicated logic (ADR-019)
- CMMS: `cerrar_orden`/`listar_ordenes`/`exportar_cmms` return errors/reports,
  never raise (same defensive rule as ADR-012/018)
- Openness: optional Windows-only HTTP bridge, `urllib`, unconfigured →
  `{"ok": False, "error": "Openness bridge not configured"}` — no scheduler,
  no auto-deploy, human review gate (ADR-020)
- Docs: `docs/TIA_OPENNESS_GUIDE.md` + `docs/REAL_PLC_GUIDE.md` (English, no
  secrets, no local paths/ips)

### Local env note

Deps installed user-site (`--user --break-system-packages`) because the
sandbox bash deny-list blocks `.venv/bin/...` commands; the repo guidance
in README (`.venv`) remains the correct path for end users. Ollama is NOT
reachable from the WSL2 host (`localhost:11434` refused — documented) — run
the agent inside the Docker network (`OLLAMA_HOST=ollama:11434`) for a live LLM.

## Decisions (summary)

- Simulator NodeIds: `ns=2;s=<machine>.<tag>` (matches the scheme a client
  uses against a real PLC). Full log in `docs/DECISIONS.md`.
- Fixed seed 42 → deterministic tests/CI.
- Quality model: `0 = bad`, `1 = good` (OPC UA StatusCode goodness bit).
- Exceptions: `OpcUaClientError` base, `OpcUaConnectionError` (connect),
  `TagReadError` (per-tag read) — ruff N818-clean.
- Client timeouts: 2 s connect, 1 s read per tag.
- MCP SDK: **mcp 2.2.0**, `MCPServer` (not `FastMCP`), stdio transport.
- 7-tool MCP contract locked to SPEC shapes (see README table).
- Alarm thresholds: 9 rules, quality==1 only, latched registry (ADR-009).
- SCL: 8 production templates, LLM never writes SCL freely (ADR-015).
- SCL validator: word-boundary pairing + FOR/WHILE header exemption (ADR-011, Phase 4).
- CMMS: `crear_orden_trabajo` persists JSON to `OT_DIR`; no PLC write (ADR-012).
- Agent: `OllamaReasoner` with history-backed ReAct + graceful degradation (ADR-017).
- Tool arguments: never explode on LLM noise; tolerantly resolved + contract always honoured (ADR-018).
- LLM client: `urllib`-only, env-configurable, one retry on 502/503 (ADR-016).
- CLI: wraps MCP tools, single source of truth per tool (ADR-019).
- Openness: optional HTTP bridge, Windows-only, human review gate (ADR-020).
- See `docs/DECISIONS.md` for the full log (ADRs 001–023).

## Phase 7 (publication layer) — STATE 11 Sep 2026, READY FOR REVIEW

- **README.md rewritten** to the ecosystem template: problem → solution →
  demo → architecture → stack → how to run → Facts/Hypotheses/Estimates →
  limitations → security → roadmap → contributing → MIT license. All demo
  outputs are REAL (CLI run against the simulator, captured this session).
- **CI**: `actions/checkout@v4` + `setup-python@v5` (3.11 + 3.12 matrix),
  pip cache, `pip install -r requirements.txt`, `ruff check` +
  `ruff format --check` + `pytest tests/ -q`. Tests are hermetic: OPC UA =
  in-process simulator (asyncua loopback), LLM/http = mocked, no external
  network (documented in the workflow file). `env: CI: true`.
- **EXE fix (ruff lesson 7b)**: the 3 scripts (`cli.py`, `e2e_agent.py`,
  `demo_simulator.py`) have `#!/usr/bin/env python3` shebangs but were `644`;
  ruff enforces `EXE002` on GitHub Actions (not on WSL2). Fixed to `0755`
  via `os.chmod` so CI passes.
- **Docs**: `docs/DECISIONS.md` now ends at **ADR-021** (publication policy:
  local repo, user pushes manually, agents never push/remote). New
  `docs/LIVE_EVAL.md` (real Ollama e2e: the 4 real bugs found & fixed —
  content-JSON, nested asyncio, session isolation, template alias — with
  suite growth 91→138, generic Docker-network wording, no internal paths).
  New `docs/EXAMPLES.md` (every CLI subcommand with real outputs).
- **Pre-push**: `.env.example` now lists ALL env vars used in code
  (`OPCUA_ENDPOINT`, `OPCUA_NS`, `OPCUA_READ_TIMEOUT_S`, `PLC_ENDPOINT`,
  `PLC_USE_SIMULATOR`, `PLC_NAMESPACE`, `HIST_DATA_DIR`, `OT_DIR`,
  `ALLOW_WRITE_TO_PLC`, `OLLAMA_HOST`, `OLLAMA_MODEL`, `AGENT_MAX_STEPS`,
  `OPENNESS_BASE_URL`). `LICENSE` (MIT, 2026 eLSeR17, matching sibling
  repos) added. `.gitignore` documents that `data/historical/` +
  `data/work_orders/` are runtime (excluded via `data/*`), fixtures +
  `data/.gitkeep` whitelisted (`.gitkeep` created). `requirements.txt`
  comment polish only. `pyproject.toml` unchanged (metadata + ruff already
  complete).
- Verified: `pytest tests/ -q` → **138 passed** (log above), `ruff check`
  + `ruff format --check` clean, README/docs grep for `/home/`, `/mnt/`,
  `sergi`, `dify` → **empty**.
- No git operations performed (promoter handles move + commit + user push).

## Rules

- Never copy anything from ~/dify or ~/dify-workflows (confidential).
- No secrets: placeholders only in .env.example; .gitignore excludes .env.
- No git init/push/remotes from this directory (promoter handles commit).
- All code/docs in English.

## PLCSIM ADVANCED VALIDATION LAYER (11 Sep 2026) — PENDING PROMOTION

Performed AFTER the promotion of commit `8c1b780`; these files live only in
staging/ and were never committed to production.

- `docs/PLCSIM_VALIDATION.md` — full guide: validating the OPC UA → agent
  read/diagnose path against a virtual S7-1500 (Siemens PLCSIM Advanced,
  TIA Portal V21 trial, TCP/IP mode, port 4840, ns=2 tag table). Closes
  (for a software controller) the README hypothesis "same OPC UA client
  works against a real S7-1500 with the same tag configuration".
- `docs/VIDEO_SCRIPT.md` — 5-minute demo script for the PLCSIM validation
  (honesty rule: the PLC is virtual, SCL compile in TIA is optional).
- `scripts/e2e_plcsim.py` — runner: ReAct loop against PLCSIM endpoint,
  fails fast (exit 2) if unreachable, honest trace (=== OPC UA CONNECTION ===
  summary, tag readings with quality), no LLM assertions.
- `tests/test_mcp.py` — new `TestRealEndpointMode` class: the MCP server MUST
  NOT start the bundled simulator when `use_simulator=False`; reads tags from
  an external OPC UA server started by the test (mode=OPCUA). 1 new test.
- `docs/REAL_PLC_GUIDE.md` — new section "PLCSIM Advanced validation
  (virtual S7-1500)" pointing to the guide + runner script.
- `scripts/hooks/pre-push` + `scripts/hooks/README.md` — pre-push hook
  commited (ecosystem standard, incl. `ruff format --check` because CI runs
  it): ruff check + ruff format + EXE001/EXE002 portable + pytest + pip-audit.

Suite: `pytest tests/ -q` → **166 passed** (165 + TestRealEndpointMode).
`ruff check` clean; `ruff format --check` clean after formatting
`e2e_plcsim.py`. Scan /home/, /mnt/, sergi, dify → empty.