# LIVE_EVAL.md — Real e2e evaluation with local Ollama

> This document records the first end-to-end evaluation of the PLC AI agent
> against the bundled OPC UA simulator using a real local LLM (`qwen2.5-coder:7b`
> via Ollama, Docker network). No hardware, no cloud, no external API keys.

## Environment

| Component | Detail |
|-----------|--------|
| LLM | `qwen2.5-coder:7b` via Ollama, Docker network (`http://ollama:11434`) |
| Agent | `scripts/e2e_agent.py` (ReAct loop, `AGENT_MAX_STEPS=8`) |
| PLC | Bundled `PlcSimulator` (asyncua, seed=42, 3 machines / 10 tags) |
| MCP tools | 7 tools via `PlcMcpServer`, stdio |
| Python | 3.11+ (Ubuntu, Docker) |

## Task

> *"Mide la temperatura del motor y si es alta, genera un bloque SCL de
> protección térmica."* (Read motor temperature; if high, generate a thermal
> protection SCL block.)

## Results

The agent successfully executed the following sequence:

1. **`leer_tags(tags=["motor.temp_C"])`** — returned `quality=1`, `value=62.47 °C`,
   timestamp fresh. Agent correctly interpreted the reading as within normal range.
2. **`generar_scl(objetivo="Protección térmica", contexto={...},
   plantilla="proteccion_termica")`** — produced a valid `FB_ProteccionTermica`
   (var-input, var-output, hysteresis logic, END_FUNCTION_BLOCK).
3. **`validar_scl(scl=...)`** — returned `valido: true`.

All output was grounded: the agent did not invent tag values, and the SCL
was produced entirely by the deterministic generator (the LLM only chose the
template and parameters).

## Bugs found and fixed during evaluation

Four real bugs surfaced during the e2e debugging session. Each was a genuine
failure that the unit tests (which use mocked LLM/OPC-UA) had not caught.
All four are fixed and have regression tests.

### 1. Content-JSON parsing (qwen2.5-coder does not use native `tool_calls`)

**Symptom:** the agent received an empty or garbled action from the LLM instead
of the expected `leer_tags` tool call.

**Root cause:** the real `qwen2.5-coder:7b` does not populate the OpenAI-style
`tool_calls` field. Instead it puts the action JSON *inside the `content`
string* (either fenced in backticks or as a bare JSON object). The original
`decide()` method only checked `tool_calls`.

**Fix:** a cascading parser now checks (1) native `tool_calls`, (2) action JSON
extracted from `content` (fenced block or bare `{...}`, validated for `name`+
`arguments`), (3) plain-text final answer, (4) one rescue attempt with a
reinforced JSON instruction before giving up gracefully.

**Regression tests:** `TestContentJSONFallback` (fenced JSON, bare JSON,
empty → rescue, unknown tool name).

### 2. Nested `asyncio.run()` in async MCP handlers

**Symptom:** `RuntimeError: asyncio.run() cannot be called from a running
event loop` when `e2e_agent.py` (itself inside `asyncio.run(main())`) invoked
MCP tools.

**Root cause:** `tools_registry.py` handlers called
`asyncio.run(server.call_tool(...))` / `run_until_complete()` from within
the async agent loop — Python forbids nested event loops.

**Fix:** `ReActAgent.run()` is now `async def`; tool handlers are converted
to `async def` awaiting `server.call_tool(...)` directly (no nested loops);
`inspect.iscoroutinefunction` provides dual-dispatch for backwards
compatibility with synchronous test mocks.

**Regression tests:** `test_async_handler_awaited`, `test_sync_handler_still_works`.

### 3. Session isolation — agent repeated the wrong task

**Symptom:** task 2 (generate SCL) repeated task 1's `leer_tags` action
instead of calling `generar_scl`.

**Root cause:** `OllamaReasoner` kept its internal `_messages` history across
`run()` calls, so the second task inherited the first task's context.

**Fix:** new `OllamaReasoner.reset()` method clears `_messages` and
`_seen_obs`; called at the top of `ReActAgent.run()` via duck-typing (code
that has `reset` is reset; mocks without it keep working). Each `run()` is
now a standalone fresh-chat session.

**Regression tests:** `TestSessionIsolation` (two runs in one agent; run 2's
messages contain only the second task).

### 4. Template alias — LLM translated the Spanish template name

**Symptom:** the LLM sent `plantilla="proteccion_thermica"` (English "th");
the generator raised `ValueError: unknown plantilla`; MCP wrapped it in
`UnexpectedToolError` and the agent run died.

**Root cause:** tools should never crash on noisy LLM arguments (the LLM is
a noisy user — ADR-018).

**Fix:** `generate_scl()` resolves `plantilla` tolerantly: normalize
(case/accents/spacing via NFKD), an EN-ES alias table (`proteccion_thermica`,
`thermal`, `protection`, …), `difflib.get_close_matches` fuzzy fallback
(cutoff 0.8), and on failure returns `("", ["Plantilla desconocida: …"])`
without raising. The MCP tool wraps the call in `try/except` as a final
defense so the `{scl, advertencias}` contract is always honoured.

**Regression tests:** `TestTemplateResolution` (5 cases); 2 `test_mcp.py`
tests (alias → contract preserved, unknown → warning + empty SCL).

## Offline deterministic SCL evaluator

The post-publication quality gate is separate from the LLM run above:

```bash
python3 scripts/evaluate_alarms.py
python3 scripts/evaluate_alarms.py --json
```

Run this inside the project environment created by `pip install -r requirements.txt`.
Ten golden cases generate real SCL through the deterministic package API, run
the structural validator, assert validated parameter-header comments, and cover all
8 templates: thermal hysteresis, pressure high/low bands, overcurrent return
thresholds, tank-level control, vibration latching, speed re-arm behavior, motor
start/stop interlocks, and operating-hours counting. The command is deterministic
and performs no network access.

This proves generator + validator coverage of the documented source-level alarm
contracts. It does **not** evaluate the LLM, compile or execute the SCL, contact
an OPC UA server, or validate behavior on a real PLC.

## Test suite growth

| Stage | Tests | Rationale |
|-------|-------|-----------|
| Phase 1 (simulator + client) | 29 | |
| Phase 2 (MCP + history + SCL + CMMS skeletons) | 53 (+24) | |
| Bugfix 1 (content-JSON parser) | 76 (+23) | agent, LLM client, prompt tests |
| Bugfix 2 (async handlers) | 78 (+2) | async-handler + sync compat |
| Bugfix 3 (session isolation) | 79 (+1) | session isolation regression |
| Bugfix 4 (dict contexto) | 101 (+22) | contexto normalization + MCP + schema |
| Bugfix 5 (template alias) | 108 (+7) | template resolution + MCP |
| Phase 5+6 (CMMS lifecycle + CLI + Openness bridge) | 138 (+30) | cmms, bridge, CLI |
| Post-publication regression baseline | 166 (+28) | SCL context/alias + simulator/agent coverage |
| Parameter security + golden evaluator | 201 (+35) | 34 generator security cases + 1 evaluator case |
| Rejected-review hardening | **222** (+21) | 8 objective-renderer cases, context/control-character safety, hostile coercion, and warning sanitization |

## Honest limitations

- The LLM (qwen2.5-coder) works for simple diagnostic flows; complex
  multi-step reasoning may still require a larger model.
- The SCL was generated and validated but *not compiled* (no Windows/TIA
  environment was available).
- No real hardware was used; all evaluation was against the simulator.
- The offline golden alarm evaluator checks generated source semantics only; it
  does not invoke an LLM, compile/execute SCL, or test a real PLC runtime.

## Commands used

```bash
# Start Ollama in Docker network (already running)
OLLAMA_HOST=ollama:11434 OLLAMA_MODEL=qwen2.5-coder:7b \
    python3 scripts/e2e_agent.py \
    "Mide la temperatura del motor y si es alta, genera un bloque SCL de proteccion termica."
```

---

*Last evaluated: September 2026. Re-run the command above against a fresh
simulator to reproduce all results.*
