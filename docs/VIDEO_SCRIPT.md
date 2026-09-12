# Video Demo Script — PLCSIM Advanced Validation (5 minutes)

> A 5:00 screen-capture demo of the **plc-ai-agent** pipeline validated
> against a virtual S7-1500 (Siemens PLCSIM Advanced).
>
> **Honesty rule (non-negotiable):** at every point where it matters, the
> narration says explicitly that the PLC is **virtual** (PLCSIM Advanced),
> not physical hardware, and that compiling the generated SCL in TIA Portal
> is the **optional next step** (Openness bridge) — already wired in the
> repo, not shown in this video.

| Time | Visual | Narration (speaker notes) |
|------|--------|---------------------------|
| **0:00–0:30** | Intro card: project name "plc-ai-agent — Local AI Agent for PLC Diagnostics & SCL Code". Then the README architecture diagram (ASCII) on screen, or the terminal with the diagram. | "Let me show you what I built: a fully local AI agent for industrial PLCs. It reads live process data from a Siemens S7-1500 over OPC UA, runs the diagnosis with a local LLM — Ollama, no cloud, no API keys — and drafts validated IEC 61131-3 SCL code. This is the architecture: OPC UA client on layer one, a ReAct agent on top, and a deterministic SCL generator on layer two that the LLM never writes freely. Today we validate the read-and-diagnose path against a Siemens PLC — a virtual one, PLCSIM Advanced, which runs the exact same OPC UA server as the physical controller." |
| **0:30–1:00** | Screen capture: PLCSIM Advanced instance running (green/RUN), then TIA Portal V21 with the S7-1500 project open, tag table visible (motor.temp_C, bomba.presion_bar, ...). | "Here is PLCSIM Advanced with a virtual S7-1500 in RUN state. The project lives in TIA Portal V21 trial — this is the same tag table the real plant would have: motor temperature, pump pressure, flow, and so on. PLCSIM Advanced exposes these tags over its native OPC UA server on port 4840, in TCP/IP mode. From the agent's perspective there is no difference from a real controller — that is exactly the point of this validation." |
| **1:00–2:00** | Terminal: `PLC_USE_SIMULATOR=false PLC_ENDPOINT=opc.tcp://<IP>:4840 ... python3 scripts/e2e_plcsim.py` — show the prompt in Spanish, then the ReAct loop appearing: `THOUGHT → call leer_tags → OBSERVATION` with real values; highlight the JSON tool calls. | "On the Linux side we run the validation script. It points the client at the PLCSIM endpoint and starts the agent — the same code path used against the simulator, but now talking to a Siemens server. The prompt is in Spanish, as an operator would type it: read the motor temperature and the pump pressure, and tell me if there is risk. Watch the ReAct loop: the agent reasons, decides to call the `leer_tags` tool, and receives the values as observations. It only reads — there is no write path, by design." |
| **2:00–3:00** | Terminal: zoom on the `=== OPC UA CONNECTION ===` block and the tag table with `quality=1` for motor.temp_C and bomba.presion_bar. | "Here is the proof on the wire. The connection summary shows mode OPCUA — meaning no bundled simulator, a real external server. The readings come back with quality equal to one — good quality — plus timestamps and engineering units, straight from the Siemens tag table. The agent now has facts, not guesses, and it separates them cleanly: HECHOS for what it measured, HIPÓTESIS for its risk assessment. This is the anti-hallucination guardrail built into the system prompt." |
| **3:00–4:00** | Terminal: second task — `generar_scl` call with `contexto={"limite": 85, "histeresis": 3}`, template `proteccion_termica`; show the generated SCL code (FB_ProteccionTermica) and then `validar_scl` returning `valido: true`. | "Layer two: instead of inventing code, the agent selects one of the eight deterministic templates and hands it the thresholds extracted from the user request — 85 degrees, hysteresis 3. The generator produces the SCL function block, and the validator confirms it is structurally valid IEC 61131-3. The LLM never writes SCL freely — it picks a template, we generate, we validate. Compiling this in TIA Portal via the Openness bridge is the next optional step, on Windows; the bridge client is already in the repo." |
| **4:00–4:40** | README.md on screen: the *Facts / Hypotheses / Estimates* table; cursor moves the OPC UA row from HYPOTHESIS to FACT, updating the evidence cell with today's date. | "And this is what today's run buys us. The README keeps an honest scoreboard. This row was a hypothesis: does the same OPC UA client work against a real S7-1500 tag configuration? After this validation, it moves to FACT — against a virtual S7-1500 in PLCSIM Advanced, with quality-one reads end to end. I keep the wording precise: virtual controller tonight; the physical PLC and the TIA compile loop remain on the roadmap." |
| **4:40–5:00** | Slide: repo name `github.com/eLSeR17/plc-ai-agent`, badge CI green, "100% local · read-only by design · human review gate". | "The repo is public — link below. Everything runs locally: OPC UA for reading, Ollama for reasoning, templates for code, and a human review gate before anything ever reaches a controller. If you build AI around industrial data, I'd love to connect — feedback and issues are welcome. Thanks for watching." |

---

## Production notes

- **Total runtime:** ~5:00. Keep each scene on time; trim narration when the
  capture is self-explanatory (the ReAct loop needs no voice-over detail).
- **Record real output.** Do not fake the terminal: if a step fails, show it
  and explain the fix (the repo degrades gracefully with a clear `exit 2`
  message when the endpoint is unreachable — an honest failure is a feature
  in a portfolio demo).
- **Prompt language.** The operator prompt is Spanish (customer vocabulary,
  matching the repo's tool naming); the narration is English (public repo).
- **No secrets.** Use placeholder/redacted IPs (`<IP>`) in what you show;
  never reveal personal data or credentials.
- **SCL scene (3:00–4:00).** Optional if recording time is tight; the
  core claim of this video is the OPC UA → agent read loop, scenes 1–4.