# DECISIONS.md — Architecture decisions and design log

> Status of this file: **Phases 1–7 (11 Sep 2026).** Each phase
> appends its decisions. Format: lightweight ADR entries
> (Status / Context / Decision / Consequences).

---

## ADR-001 — OPC UA over raw TCP vs. vendor-specific PLC protocols

- **Status:** Accepted (Phase 1)
- **Context:** Layer 1 must read tags from a real Siemens S7-1500 *and* from a
  local simulator. The S7-1500 ships with a native OPC UA server on port 4840;
  no gateway or extra hardware is required to talk OPC UA to it.
- **Decision:** Use **OPC UA** (`asyncua`, the official/maintained Python
  implementation) as the single transport for both the real PLC and the
  simulator. NodeId scheme `ns=2;s=<machine>.<tag>` is used by both so client
  code is identical regardless of target.
- **Consequences:** (+) One protocol, one client code path, secure by default
  when talking to a real PLC (TLS can be layered later); (−) proprietary
  S7 functions (e.g. diagnostic buffers via S7-Comm) are out of scope for now.

## ADR-002 — Simulator generates physiological curves with seeded failures

- **Status:** Accepted (Phase 1)
- **Context:** Tests and CI need deterministic, repeatable data. Running a
  monitoring layer against a real PLC in CI is impractical (no hardware).
- **Decision:** The simulator synthesizes each tag as a *physiological base
  curve* (sinusoidal + slow drift) with **injected failure events** defined in
  a per-machine fault recipe. A fixed seed (`seed=42`) makes every run
  byte-for-byte reproducible in tests. `~30–100 ms per read` keeps the loop
  realistic vs. a real PLC poll cycle.
- **Consequences:** (+) Deterministic tests; (+) fault-injection lets the
  future MCP/diagnostic layer be evaluated on known failure signatures;
  (−) simulated data is not real vibration spectra — fine for the monitoring
  contract, not for ML training.

## ADR-003 — Tag value quality model: 0 = bad, 1 = good

- **Status:** Accepted (Phase 1)
- **Context:** OPC UA clients must expose a quality alongside each value; the
  eventual agent must not act on stale/bad values.
- **Decision:** Each `TagReading` carries `quality` derived from the OPC UA
  `StatusCode` goodness bit (`0 = bad`, `1 = good`). No intermediate "uncertain"
  in the public contract — the simulator always produces good values, and a
  real-PLC integration maps uncertain → bad (conservative).
- **Consequences:** (+) Simple contract for the agent layer; (−) loses the
  OPC UA uncertain semantics at the boundary, acceptable for a read-only
  diagnostic layer.

## ADR-004 — Client timeout policy

- **Status:** Accepted (Phase 1)
- **Context:** A block on the floor (or a network stall) must not hang the
  agent.
- **Decision:** Connect timeout **2 s**, read timeout **1 s per tag**, applied
  via asyncua's `timeout` parameter and explicit `asyncio.wait_for` guards.
  A timeout surfaces as a `TagReadError` with the tag name, never as a
  silent `None`.
- **Consequences:** (+) Fast failure, clean agent-facing errors; (−) a PLC
  slower than 1 s per tag will need the timeout tuned via env var
  (`OPCUA_READ_TIMEOUT_S`, added when the config module lands).

## ADR-005 — Skeleton packages for Phases 2–5 exist from Phase 1

- **Status:** Accepted (Phase 1)
- **Context:** The orchestrator asked for `__init__.py` + package skeleton
  only; later phase builders own the implementation.
- **Decision:** Create empty-but-named packages `mcp/`, `agent/`, `scl/`,
  `cmms/` under `src/plc_ai/` so the promoted tree already has the final
  layout. No implementation code beyond the skeleton in this phase.
- **Consequences:** (+) Clean namespace from day one; (−) empty packages can
  look odd to a reviewer — each `__init__.py` states its purpose in a docstring.

## ADR-006 — No writes to the PLC, ever, by default

- **Status:** Accepted (Phase 1, permanent)
- **Context:** An LLM that can write OPC UA could stop a production line.
- **Decision:** The Phase 1 client is **read-only** (`read_tags`, later
  `browse/list`). Write capability is gated behind `ALLOW_WRITE_TO_PLC=false`
  in `.env.example` and is not implemented until Phase 4 lands the
  human-in-the-loop review gate. SCL output is validated and reviewed by a
  human before download; the agent never downloads autonomously.
- **Consequences:** (+) Safety-first posture that reviewers/recruiters can
  verify in one grep; (−) write-path tests must wait for Phase 4.

## ADR-007 — MCP SDK: `mcp>=2.0` and the `MCPServer` class

- **Status:** Accepted (Phase 2)
- **Context:** The MCP layer needs an official, maintained SDK; `mcp` 2.x is
  current (2.2.0 installed and verified). 2.x renamed the old entry point
  `FastMCP` to **`MCPServer`** (`mcp.server.mcpserver`) with the same
  decorator API.
- **Decision:** Use `MCPServer` with `@server.tool(name=..., description=...)`
  on plain Python functions, **stdio transport** via `server.run_stdio_async()`
  (per-agent transport, simplest with local Ollama agents). All 7 tools are
  registered as async functions; return `dict` values (serialized by the SDK).
- **Consequences:** (+) One-line delegation: `PlcMcpServer.call_tool` /
  `list_tools` wrap the SDK so tests and demos drive tools in-process;
  (+) `list_tools()` exposes the JSON schema derived from type hints;
  (−) the SDK (not our code) formats the JSON payloads — contract tests assert
  exact field names on the raw output.

## ADR-008 — Seven-tool MCP contract (exact, spec-defined)

- **Status:** Accepted (Phase 2)
- **Context:** The orchestrator fixed the tool names and exact JSON shapes.
- **Decision:** Implement exactly `leer_tags`, `leer_estado`, `leer_alarmas`,
  `historial_sensores`, `crear_orden_trabajo`, `generar_scl`, `validar_scl`
  with the spec field names (see README table). Spanish tool names follow the
  user's shop-floor vocabulary; code/README stay in English.
- **Consequences:** (+) Contract tests lock the shapes (tests/test_mcp.py);
  (−) field renames need a deliberate spec change.

## ADR-009 — Alarm thresholds and quality gating

- **Status:** Accepted (Phase 2)
- **Context:** `leer_alarmas` must return actionable, false-positive-resistant
  alarms from live readings.
- **Decision:** One threshold rule per monitored tag (`ALARM_THRESHOLDS`,
  9 rules: e.g. `motor.temp_C > 80 → ALTA`, `bomba.presion_bar < 3.0 → ALTA`,
  `cinta.velocidad_mps < 1.0 → MEDIA`). Registrations are **latched**
  (alarm id + `since` timestamp kept while above threshold) so a spike is not
  lost. Readings with `quality != 1` are ignored (never alarm on bad data).
- **Consequences:** (+) Deterministic, documented rules; (+) quality gate
  matches ADR-003; (−) thresholds are static — a future config file/env var
  could tune them per site.

## ADR-010 — History: CSV files, `tag,t,v`, optional aggregation

- **Status:** Accepted (Phase 2)
- **Context:** `historial_sensores` needs data the simulator does not keep
  (it only serves live values). A committed fixture gives CI deterministic
  historical data.
- **Decision:** `data_gen.py` writes plain CSV (`tag,t,v`) with deterministic
  values (fixed seed 42); `history.load_series()` reads it with ISO-8601
  time filters and optional aggregation (`raw` default, `avg`/`min`/`max`
  into hourly buckets). Committed fixture `data/fixtures/history_1d_example.csv`
  (1 day, 10-min interval, anchored `2026-09-04T00:00:00Z` → 144 points/tag);
  bulk `data/historical/` remains gitignored.
- **Consequences:** (+) No binary store, diffable, easily regenerated;
  (+) exact point counts in tests; (−) CSV is not time-series-optimized —
  fine for this scale.

## ADR-011 — SCL Phase 2 = template generator + structural validator

- **Status:** Accepted (Phase 2; Phase 4 replaces with full parser + LLM review)
- **Context:** The layer-2 contract must exist before the Phase 3 agent calls
  it; a full IEC 61131-3 parser is a Phase 4 concern.
- **Decision:** `generar_scl` returns an SCL block from a template
  (`proteccion_termica` / `proteccion_presion`) with warnings instead of
  fabrication; `validar_scl` is deliberately **structural and conservative**:
  balanced `FUNCTION_BLOCK`/`IF`/`VAR*` pairs (word-boundary matched — naive
  `str.count` double-counts because `END_IF` contains `IF`), balanced parens,
  `:=`-with-`;` assignment checks, and unknown ALL-CAPS tokens as warnings.
  Comments are stripped before counting.
- **Consequences:** (+) Catches the usual generated-code mistakes cheaply;
  (+) zero false negatives on good templates; (−) not a semantic checker —
  documented limitation until Phase 4.

## ADR-012 — CMMS: JSON files in `OT_DIR`, never a PLC write

- **Status:** Accepted (Phase 2)
- **Context:** Phase 5's CMMS integration needs a visible, reviewable artifact
  today.
- **Decision:** `crear_orden_trabajo` writes a JSON work order
  (`id_ot = uuid4().hex[:8]`, `estado: "abierta"`) into `OT_DIR`
  (`ot_<id>.json`), validated against `MAQUINAS`/`PRIORIDADES` enums. It never
  writes to the PLC (ADR-006 holds). `load_work_order()` enables later
  list/status tools.
- **Consequences:** (+) Human-reviewable trail; (+) zero system risk;
  (−) a real CMMS API adapter remains a later phase decision.

## ADR-013 — Env config: `PLC_*` names shared by both layers

- **Status:** Accepted (Phase 2)
- **Context:** Phase 1 used `OPCUA_ENDPOINT`/`OPCUA_NS`; the MCP server must
  not duplicate or contradict them.
- **Decision:** `.env.example` documents the `PLC_*` family
  (`PLC_ENDPOINT`, `PLC_USE_SIMULATOR`, `PLC_NAMESPACE`, `HIST_DATA_DIR`,
  `OT_DIR`); `PlcMcpServer` reads `PLC_ENDPOINT` with `OPCUA_ENDPOINT` as
  fallback so a single endpoint config serves both layers.
- **Consequences:** (+) One endpoint to configure; (−) two aliases to keep in
  sync — documented in `.env.example`.

## ADR-014 — Agent skeleton before the LLM (Phase 3 prep)

- **Status:** Accepted (Phase 2)
- **Context:** Phase 3 wires Ollama; the loop must be testable without a model.
- **Decision:** `agent/agent.py` defines the ReAct protocol pieces —
  `ToolSpec`, `AgentAction(kind: thought|tool|final)`, `AgentStep`, `AgentRun`,
  and a `ReActReasoner` interface. `ReActAgent.run()` executes the loop
  (thought → action → observation) against a mock-able reasoner; without one it
  raises `NotImplementedError` until Phase 3. `SYSTEM_PROMPT` already encodes
  the anti-hallucination rules (never assume a quality/unit, ask for a tag).
- **Consequences:** (+) Unit-tested loop independent of the LLM;
  (+) Phase 3 only implements a real reasoner; (−) prompt tuning happens live
  with qwen2.5-coder:7b.

## ADR-015 — SCL Phase 4: four production templates, LLM never writes SCL freely

- **Status:** Accepted (Phase 4)
- **Context:** Phase 2 shipped two skeleton templates; Phase 4 must be ready
  for the agent (Phase 3) to generate real SCL through the MCP tool.
- **Decision:** `generator.py` now ships **four** documented templates —
  `proteccion_termica` (latched alarm with hysteresis), `control_arranque_parada`
  (motor start/stop with seal-in + interlock + start-up fault),
  `acumulador_horas` (DINT hours counter) and `supervision_presion` (band
  alarms). The LLM only chooses the template + parameters; `generate_scl()`
  renders exact SCL deterministically **and returns a warnings list** that the
  MCP tool surfaces ("review before download"). The validator was upgraded to
  case-insensitive keywords, `(* *)` block-comment stripping, `VAR*` family
  matching, FOR/WHILE header exemption (`FOR i := 0 TO 10 BY 1 DO` is not an
  assignment line), and variable-identifier checks.
- **Consequences:** (+) Deterministic, reviewable SCL; (+) honest warnings in
  the tool output; (−) free-form SCL design is *by design* out of scope for the
  agent (human writes or TIA Openness edits it).

## ADR-016 — Phase 3 LLM client: urllib-only, env-configurable, retry once

- **Status:** Accepted (Phase 3)
- **Context:** The agent must call a local Ollama model with zero extra
  dependencies (keeps the repo dependency-light and CI-safe).
- **Decision:** `llm_client.OllamaChatClient` uses only `urllib.request`
  against `OLLAMA_HOST` (default `localhost:11434`; set `ollama:11434` when
  running inside the Docker network `docker_default`) + `OLLAMA_MODEL`
  (default `qwen2.5-coder:7b`). Timeouts: 5 s connect, 90 s read. One retry on
  502/503; `URLError`/HTTP errors surface as `ConnectionError` with the host in
  the message. Responses must contain a `message` dict — otherwise `ValueError`.
- **Consequences:** (+) No dependency on `requests`/`openai`; (+) host policy
  matches the repo portfolio pattern (Ollama reachable only inside
  `docker_default`, never exposed on the host); (−) streaming is not supported
  (fine for a step-by-step ReAct loop).

## ADR-017 — Phase 3 reasoner: history-backed ReAct + graceful degradation

- **Status:** Accepted (Phase 3)
- **Context:** The ReAct loop (ADR-014) needs a decision maker that remembers
  previous observations and cannot crash the plant if the LLM is down.
- **Decision:** `OllamaReasoner` keeps a per-run conversation history
  (task → tool results → decisions). Tool schemas are converted to the
  Ollama/OpenAI function-calling format via `tools_registry.ollama_tools_schema()`.
  On any `ConnectionError`/`ValueError` the reasoner returns a **controlled
  final answer** ("No se pudo contactar el modelo local…") instead of raising —
  the agent never crashes the loop. `AGENT_MAX_STEPS` (default 8) bounds the
  loop. The anti-hallucination guardrails from Phase 2's `SYSTEM_PROMPT`
  (quality == 1 AND timestamp ≤ 120 s to assert a value; separate
  HECHOS/HIPÓTESIS; NEVER download to a running PLC) are enforced by prompt AND
  by the deterministic tool layer.
- **Consequences:** (+) Agent is usable even with the model down (read-only
  diagnostics still flow through tools); (+) loop is bounded; (−) prompt
  enforcement is advisory for the LLM — the deterministic validator/generator
  (ADR-015) is the real hard gate.

## ADR-018 — Tools never explode on noisy LLM arguments

- **Status:** Accepted (Phase 4, e2e bugfix 5)
- **Context:** Real e2e run: `qwen2.5-coder:7b` translated a template name to
  English — `proteccion_thermica` (English "th") — the generator raised
  `ValueError: unknown plantilla ...`, MCP wrapped it in `UnexpectedToolError`
  and the whole agent run died. The LLM is a noisy user; argument mistakes are
  the norm, not the exception.
- **Decision:** Tool argument handling is defensive by default:
  - `generate_scl()` resolves `plantilla` tolerantly: case/spacing/accent
    normalization, an EN–ES alias table (`thermal`, `protection`,
    `proteccion_thermica`, `start_stop`, `hours_counter`, …), and a
    `difflib.get_close_matches` fuzzy fallback (cutoff 0.8) against the
    canonical names.
  - If nothing resolves, the generator returns `("", ["Plantilla desconocida:
    ... Disponibles: ..."])` — it **never raises**.
  - The MCP tool wraps the generator call in `try/except` as a final defense:
    any unexpected exception becomes `{"scl": "", "advertencias": ["error: ..."]}`
    so the `{scl, advertencias}` contract is always honoured and MCP never sees
    a `ToolError` from this tool. The agent reads the warnings and retries.
- **Consequences:** (+) The agent survives bad template names and recovers by
  reading the warnings; (+) contract shape is stable for the LLM and tests;
  (+) the exact canonical keys are now advertised in the tool description so
  the LLM copies them; (−) fuzzy matching can silently map a very close
  misspelling to a template the user did not intend — mitigated because the
  resolved canonical name is echoed back in the generated SCL comments and
  the human review gate (ADR-015) still applies before any download.

## ADR-019 — CLI wraps the MCP tools, never duplicates their logic

- **Status:** Accepted (Phase 5)
- **Context:** Phase 5 adds a human-friendly command line (`scripts/cli.py`)
  for the same seven tools the agent uses. Duplicating tag reads, alarm
  evaluation or SCL validation in a second code path would drift apart from
  the agent's view of the plant.
- **Decision:** Every PLC-facing CLI command (`tags`, `estado`, `alarmas`,
  `historico`) instantiates `PlcMcpServer(use_simulator=True)` and routes the
  request through `server.call_tool(...)`. The CMMS commands call the
  `plc_ai.cmms` functions directly (they are MCP-server-free by design) and
  the SCL commands call `generate_scl`/`validate_scl` — the same functions the
  MCP server wraps. `--json` is accepted both before and after the subcommand
  (a hidden parent-parser flag) so scripting is not position-sensitive.
- **Consequences:** (+) One source of truth per tool; (+) CLI demos double as
  agent-contract demos; (−) CLI boot includes simulator startup, so each
  command is ~2 s — acceptable for an interactive tool.

## ADR-020 — TIA Openness: optional HTTP/JSON bridge, never auto-deployed

- **Status:** Accepted (Phase 6)
- **Context:** Compiling the generated SCL requires Siemens TIA Portal
  Openness — a **Windows-only** API (.NET, TIA V20 recommended) that since
  V18 demands a license and rejects bots/scripts on Siemens' Eigen Engineering
  Agent terms. A Python process inside this Linux repo cannot call it
  directly, and pushing code into a running controller must never be
  autonomous.
- **Decision:** Phase 6 ships a small **optional** HTTP/JSON adapter
  (`plc_ai/openness/bridge_client.py`) that talks to a user-provided Windows
  Openness bridge on the LAN (`OPENNESS_BASE_URL`). It is `urllib`-only,
  returns controlled-error dicts when unconfigured (`{"ok": False, "error":
  "Openness bridge not configured"}`), and documents the full integration
  contract in `docs/TIA_OPENNESS_GUIDE.md` (compile → status → download →
  human review in a maintenance window). There is no scheduler, no
  auto-download, and no write path to production: the human review gate of
  ADR-015 still applies.
- **Consequences:** (+) The repo is honest about the hardware/OS boundary and
  still verifiable on Linux (tests mock the HTTP round-trip); (+) no
  Windows-service code ships in a public repo; (−) real compile feedback
  still requires the user's TIA Portal installation — by design.

## ADR-021 — Publication: GitHub local repo, user pushes manually

- **Status:** Accepted (Phase 7)
- **Context:** The portfolio GitHub ecosystem uses a multi-agent pipeline
  (`portfolio-builder` → `portfolio-reviewer` → `portfolio-promoter`).
  The builder operates entirely within a `staging/` directory and never
  performs git operations. The promoter moves staging to the repo root,
  commits locally, and the user then pushes to GitHub under their own
  account.
- **Decision:** No subagent ever runs `git push`, `git remote add`, or
  `gh auth`. The repo is a local project; GitHub upload is the
  user's responsibility. CI runs on GitHub Actions (on push), not as a
  gate enforced by the agent.
- **Consequences:** (+) the agent cannot accidentally expose code before
  the user has reviewed it; (+) the user retains full control of their
  GitHub account and publishing cadence; (−) the user must run
  `git push` manually after the promoter commits.

## ADR-022 — Parameter extraction from user text: 3-layer defense

- **Status:** Accepted (IA-layer refinement, 11 Sep 2026)
- **Context:** A real e2e run with `qwen2.5-coder:7b` showed the LLM using
  template **defaults** (limite=80, histeresis=2) instead of the thresholds
  the user actually stated ("limite 85 °C y histeresis de 3 °C"). The
  threshold values were expressed in natural language and never reached the
  generator as structured parameters.
- **Decision:** Three complementary layers close the gap: (1) `SYSTEM_PROMPT`
  instructs the model to pass numeric thresholds as a `contexto` JSON object
  with the exact template keys (never prose); (2) `generator.py` normalises
  parameter keys through `_PARAM_ALIASES` (EN variants / LLM misspellings
  such as `limit_C`/`hysteresis_C`/`presion_high` → canonical Spanish keys);
  (3) if the model still sends **free text**, a deterministic regex-only
  heuristic (`_extract_params_from_text`) infers explicit thresholds with
  two priorities: key-phrase + number ("limite 85", "hysteresis de 3"),
  then number + engineering unit ("85 °C", "6 bar"). Inferred values are
  applied and the caller receives an honest warning ("parametros inferidos
  del texto del usuario … (el LLM mando contexto como texto libre)"). No
  LLM round-trip is involved: the heuristic is deterministic and testable.
- **Consequences:** (+) the user's stated thresholds reach the generated SCL
  even when the model is sloppy (verified: `limite 85 grados y histeresis de
  3` → `parametros: limite=85, histeresis=3`); (+) defaults are still a safe
  fallback and always warned about; (−) the heuristic intentionally returns
  `{}` on ambiguous text, falling back to defaults + warning (never guesses).

## ADR-023 — Eight production SCL templates

- **Status:** Accepted (IA-layer refinement, 11 Sep 2026)
- **Context:** Phase 4 shipped four templates; the LLM-facing tool surface
  advertised only those. Supervision of speed, current and vibration plus
  tank-level control are recurring plant automation needs and give the
  agent (and the portfolio demo) a much wider, still-100%-deterministic
  generation surface.
- **Decision:** `generator.py` now ships **8 templates** —
  `proteccion_termica`, `supervision_presion`, `supervision_velocidad`,
  `supervision_corriente`, `supervision_vibracion`,
  `control_nivel_tanque`, `control_arranque_parada`, `acumulador_horas`.
  Each follows the same pattern (FUNCTION_BLOCK + VAR_INPUT/VAR_OUTPUT/VAR,
  commented step logic, `_HEADER`/`_GENERATED_TAG`, `// Objetivo:` and an
  embedded `parametros:` comment), passes the structural validator, and is
  registered with documented defaults in `_TEMPLATE_PARAMS`, name aliases in
  `_TEMPLATE_ALIASES`, and parameter-key aliases in `_PARAM_ALIASES`. The
  tool descriptions (`mcp/server.py`, `tools_registry.py`) advertise all 8
  with their exact parameter keys so the LLM can fill `contexto` correctly.
- **Consequences:** (+) deterministic generation stays the rule (ADR-015):
  the LLM only selects a template and parameters; (+) every template is
  independently testable (`TestNewTemplates`); (−) templates are structural
  skeletons — business-specific logic still needs human review before
  download (unchanged safety invariant).

## ADR-024 — Untrusted input boundary: inert text, exact-type numbers, never raise

- **Status:** Accepted (security hardening, 25 Sep 2026)
- **Context:** ADR-015 states the central claim of Layer 2: the LLM selects a
  template, it never writes SCL freely. A probe against the pre-hardening
  generator falsified that claim: a multi-line `objetivo` escaped its `//`
  comment and injected a real `FUNCTION_BLOCK FB_Pwned` alongside the intended
  block, and the project's own `validate_scl()` returned `valido=True` with
  `errores=[]` — the validator agreed with the attacker. The same probe showed a
  caller-supplied `float` subclass accepted silently, with no type check and no
  warning. The documented "never raises" contract was held ad hoc by tolerance
  rather than by an explicit boundary, and so only incompletely: coercion failures
  were not enumerated, and unknown parameter keys were echoed verbatim into
  warnings, a log-forging path.
  Regression scope: `tests/test_scl.py` grew 52 -> 107 collected cases, suite 222.
- **Decision:** Treat every caller-controlled value as untrusted at the
  generator boundary:
  - All free text (`objetivo`, free-text `contexto`) is flattened into **inert
    SCL line comments, each capped at 1200 characters**. Line breaks and Unicode
    control/format characters become spaces, whitespace is collapsed, and `(*`/`*)`
    block-comment delimiters are neutralized. Confining the text to a `//` line
    comment is the containment mechanism, so no token inside it is ever
    executable. Additionally, the `FB_` prefix is rendered `FB-` so untrusted
    text cannot present itself as a function-block name. No free text is ever
    interpolated into executable SCL.
  - Numbers are coerced with **exact type checks** (`type(x) is int|float|str`,
    never `isinstance`), so a caller-supplied subclass can never have its
    `__float__`/`__str__`/`keys` invoked. Conversion failures are caught
    explicitly — there is no blanket `except Exception` in `src/plc_ai/scl/`.
  - `_TEMPLATE_RANGES` declares the engineering range of every numeric
    parameter and `_TEMPLATE_BAND_ORDER` declares band ordering, rejecting
    unit mistakes and inverted bands.
  - **Warning text does not echo untrusted content.** Free text, parameter values
    and parameter keys are never echoed — an unrecognized parameter is reported
    as a count, not as a key name. An unrecognized template name is echoed only
    after a no-newline / no-control-character check; otherwise a fixed phrase
    replaces it. Log forging is blocked at the source, so tool output and logs
    cannot be forged.
  - `generate_scl()` returns `(scl, advertencias)` on every path, including
    unresolvable templates and hostile values.
  The invariant is regression-tested, not merely intended: `tests/test_scl.py`
  covers the boundary (52 -> 107 cases) and the full suite is 222.
- **Consequences:** (+) ADR-015's central claim is now actually enforced rather
  than documented, and a reviewer can verify it in the README's demo `text` block
  (section 7); (+) the generator has no code-execution path from its arguments;
  (+) a `bytes` contexto that previously raised `TypeError` now degrades to a
  warning plus template defaults; (−) exact-type checking is strict by design:
  legitimate `dict` subclasses such as `OrderedDict`, which `isinstance` used to
  accept, are now rejected as `contexto`; (−) unknown-parameter warnings report a
  count rather than the key name, which is slightly worse for debugging a
  mis-keyed LLM payload.

---

## Open questions (for later phases)

- TLS/security policy for real-PLC connections (user/password vs. certificate).
- Tag browsing strategy on a real S7-1500 (namespace `ns=2` vs `ns=3`);
  plan: make the namespace configurable via `PLC_NAMESPACE`.
- ~~Phase 3 model choice: qwen2.5-coder:7b vs qwen2.5:7b~~
  **RESOLVED (Phase 3):** default `qwen2.5-coder:7b`, configurable via `OLLAMA_MODEL`.
- Historical data retention: keep file-per-day under `HIST_DATA_DIR`?
  (data_gen.py already supports day-scoped outputs.)
- ~~SCL parser strategy in Phase 4: hand-rolled lexer vs. tree-sitter grammar vs.~~
  ~~TIA Portal Openness compile-only feedback loop.~~
  **RESOLVED (Phase 4):** structural validator + 4 deterministic templates; full
  semantic parser deferred to Phase 5 + TIA Openness compile feedback.
- ~~CMMS integration: local JSON adapter (current) vs. a real CMMS REST API.~~
  **RESOLVED (Phase 5):** local JSON adapter + SAP-PM-style CSV export
  (`exportar_cmms`) cover the portfolio scope; a remote CMMS API is out of
  scope (extra dependency, no demo value).