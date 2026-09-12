#!/usr/bin/env python3
"""End-to-end validation of the agent against **Siemens PLCSIM Advanced**.

This is the PLCSIM counterpart of ``scripts/e2e_agent.py``: instead of the
bundled asyncua simulator, the server connects to the OPC UA endpoint exposed
by a **virtual S7-1500** running inside PLCSIM Advanced (TCP/IP mode). The
agent runs the full ReAct loop against that endpoint — the same code path a
real S7-1500 would exercise.

Requirements
------------
- Siemens TIA Portal V21 trial with PLCSIM Advanced installed (Windows).
- PLCSIM Advanced running in **TCP/IP** mode (e.g. PLCSIM Virtual Eth
  Adapter), listening on port 4840.
- An S7-1500 project loaded with the tag table described in
  ``docs/PLCSIM_VALIDATION.md`` (namespace ``ns=2``, at minimum the tags
  ``motor.temp_C`` and ``bomba.presion_bar``).
- A local LLM reachable via Ollama (``OLLAMA_HOST``/``OLLAMA_MODEL``), e.g.
  ``qwen2.5-coder:7b`` inside the Docker network (``ollama:11434``).

Usage::

    PLC_USE_SIMULATOR=false PLC_ENDPOINT=opc.tcp://<host>:4840 \\
        OLLAMA_HOST=ollama:11434 OLLAMA_MODEL=qwen2.5-coder:7b \\
        PYTHONPATH=src python3 scripts/e2e_plcsim.py

``PLC_ENDPOINT`` defaults to ``opc.tcp://127.0.0.1:4840``. If the endpoint is
not reachable the script fails fast with a clear message and exit code 2 —
it never hangs and never retries in a loop. Full setup and troubleshooting
are documented in ``docs/PLCSIM_VALIDATION.md``.

The output is an honest trace of what the agent did: steps, final answer and
an ``=== OPC UA CONNECTION ===`` summary (endpoint, server state, tags read).
There are no assertions on the LLM output — the result depends on the model.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

# Bootstrap src/ into path (matches e2e_agent.py / demo_simulator.py pattern).
_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from plc_ai.agent.agent import OllamaReasoner, ReActAgent  # noqa: E402
from plc_ai.agent.llm_client import OllamaChatClient  # noqa: E402
from plc_ai.agent.tools_registry import build_tools  # noqa: E402
from plc_ai.mcp.server import PlcMcpServer  # noqa: E402
from plc_ai.opcua_client import OpcUaConnectionError  # noqa: E402

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

#: Read-only diagnostic task: one PLC read loop, no work-order generation.
TASK = (
    "Lee la temperatura del motor (motor.temp_C) y la presion de la bomba "
    "(bomba.presion_bar) del PLC. Indica si hay riesgo."
)


def _result_json(result: object) -> Any:
    """Extract the JSON payload from an in-process ``call_tool`` result."""
    if hasattr(result, "content") and result.content:
        text = result.content[0].text
        try:
            return json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return text
    return result


def _print_steps(run: Any, title: str = "Agent Steps") -> None:
    """Pretty-print the ReAct trace (same format as e2e_agent.py)."""
    print(f"\n=== {title} ===")
    for i, step in enumerate(run.steps, 1):
        tag = step.kind.upper()
        extra = f"  tool={step.tool}" if step.tool else ""
        extra += f"  args={step.arguments}" if step.arguments else ""
        print(f"  [{i:2d}] {tag}: {step.content[:200]}{extra}")


async def main() -> None:
    endpoint = os.getenv("PLC_ENDPOINT", "opc.tcp://127.0.0.1:4840")
    host = os.getenv("OLLAMA_HOST", "localhost:11434")
    model = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b")
    max_steps = int(os.getenv("AGENT_MAX_STEPS", "8"))

    print("=== plc-ai-agent e2e vs PLCSIM Advanced ===")
    print(f"Ollama: {host} / {model}")
    print(f"PLC endpoint: {endpoint} (use_simulator=false)\n")

    # -- start MCP server WITHOUT the bundled simulator (real endpoint) --
    server = PlcMcpServer(
        endpoint=endpoint,
        use_simulator=False,
        hist_dir=Path("data/historical"),
        ot_dir=Path("data/work_orders"),
    )
    try:
        await server.start()
    except (OpcUaConnectionError, OSError) as exc:
        print(
            f"PLCSIM Advanced not reachable at {endpoint}. "
            "Is PLCSIM Advanced running with TCP/IP mode? (exit 2)"
        )
        log.debug("connection error detail: %s", exc)
        sys.exit(2)
    print("[server] OPC UA client connected (no simulator)\n")

    try:
        # -- build tools + LLM client + reasoner + agent --
        tools = build_tools(server)
        print(f"[tools] {len(tools)} tools registered: {[t.name for t in tools]}\n")

        llm_client = OllamaChatClient(host=host, model=model)
        reasoner = OllamaReasoner(llm_client, tools)
        agent = ReActAgent(tools=tools, reasoner=reasoner, max_steps=max_steps)

        # -- read-only diagnostic task --
        print(f"--- Task ---\n{TASK}\n")
        run = await agent.run(TASK)

        _print_steps(run)
        print(f"\n=== Final Answer ===\n{run.final_answer}")
        print(f"\n(truncated: {run.truncated}, steps: {len(run.steps)})")

        # -- OPC UA connection summary: what the agent actually touched --
        print("\n=== OPC UA CONNECTION ===")
        estado = _result_json(await server.call_tool("leer_estado", {}))
        if isinstance(estado, dict):
            print(f"  endpoint: {estado.get('plc')}")
            print(
                "  mode: {mode} | last_scan_ms: {ms} | uptime_s: {up}".format(
                    mode=estado.get("mode"),
                    ms=estado.get("last_scan_ms"),
                    up=estado.get("uptime_s"),
                )
            )
        else:
            print(f"  endpoint: {endpoint}")

        tag_obs = [s for s in run.steps if s.kind == "observation" and s.tool == "leer_tags"]
        if tag_obs:
            result = tag_obs[-1].result
            tags = result.get("tags") if isinstance(result, dict) else None
            if isinstance(tags, list):
                print("  tags read:")
                for tag in tags:
                    name = tag.get("name", "?")
                    value = tag.get("value", "?")
                    unit = tag.get("unit", "")
                    quality = tag.get("quality", "?")
                    print(f"    {name} = {value} {unit} (quality={quality})")
        print("\n(done)")

    finally:
        await server.stop()
        print("[server] stopped")


if __name__ == "__main__":
    asyncio.run(main())
