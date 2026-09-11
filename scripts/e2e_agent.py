#!/usr/bin/env python3
"""End-to-end agent demo: simulator + Ollama + MCP tools + ReAct loop.

Reads ``OLLAMA_HOST`` (default ``localhost:11434``) and ``OLLAMA_MODEL``
(default ``qwen2.5-coder:7b``).

Usage::

    PYTHONPATH=src python3 scripts/e2e_agent.py
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import sys
from pathlib import Path

# Bootstrap src/ into path (matches demo_simulator.py pattern).
_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from plc_ai.agent.agent import ReActAgent  # noqa: E402
from plc_ai.agent.llm_client import OllamaChatClient  # noqa: E402
from plc_ai.agent.tools_registry import build_tools  # noqa: E402
from plc_ai.mcp.server import PlcMcpServer  # noqa: E402

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def main() -> None:
    host = os.getenv("OLLAMA_HOST", "localhost:11434")
    model = os.getenv("OLLAMA_MODEL", "qwen2.5-coder:7b")
    max_steps = int(os.getenv("AGENT_MAX_STEPS", "8"))

    endpoint = f"opc.tcp://127.0.0.1:{_free_port()}"

    print("=== plc-ai-agent e2e ===")
    print(f"Ollama: {host} / {model}")
    print(f"Simulator: {endpoint}\n")

    # -- start MCP server + simulator --
    server = PlcMcpServer(
        endpoint=endpoint,
        use_simulator=True,
        hist_dir=Path("data/historical"),
        ot_dir=Path("data/work_orders"),
    )
    await server.start()
    print("[server] simulator + OPC UA client started\n")

    try:
        # -- build tools (sync handlers wrapping async server) --
        tools = build_tools(server)
        print(f"[tools] {len(tools)} tools registered: {[t.name for t in tools]}\n")

        # -- build LLM client + reasoner + agent --
        llm_client = OllamaChatClient(host=host, model=model)
        from plc_ai.agent.agent import OllamaReasoner

        reasoner = OllamaReasoner(llm_client, tools)
        agent = ReActAgent(
            tools=tools,
            reasoner=reasoner,
            max_steps=max_steps,
        )

        # -- task 1: diagnostic --
        task1 = (
            "Lee la temperatura del motor (motor.temp_C) y la presion de la bomba "
            "(bomba.presion_bar). Indica si hay riesgo. Si la temperatura supera "
            "80 °C, genera una orden de trabajo."
        )
        print(f"--- Task 1 ---\n{task1}\n")
        run1 = await agent.run(task1)

        print("=== Agent Steps ===")
        for i, step in enumerate(run1.steps, 1):
            tag = step.kind.upper()
            extra = f"  tool={step.tool}" if step.tool else ""
            extra += f"  args={step.arguments}" if step.arguments else ""
            print(f"  [{i:2d}] {tag}: {step.content[:200]}{extra}")

        print(f"\n=== Final Answer ===\n{run1.final_answer}")
        print(f"\n(truncated: {run1.truncated}, steps: {len(run1.steps)})")

        # -- task 2: SCL generation (FASE 4 integration) --
        print("\n\n--- Task 2 (SCL) ---")
        task2 = "Genera una proteccion termica para el motor con limite 85 °C y histeresis de 3 °C."
        print(f"{task2}\n")
        run2 = await agent.run(task2)

        print("=== Agent Steps ===")
        for i, step in enumerate(run2.steps, 1):
            tag = step.kind.upper()
            extra = f"  tool={step.tool}" if step.tool else ""
            extra += f"  args={step.arguments}" if step.arguments else ""
            print(f"  [{i:2d}] {tag}: {step.content[:200]}{extra}")

        # Surface the generated SCL (if any): shows whether the LLM passed the
        # user's numeric thresholds (e.g. limite=85, histeresis=3) or fell back
        # to template defaults. Honest exposure only — no asserts (model output).
        scl_obs = [s for s in run2.steps if s.kind == "observation" and s.tool == "generar_scl"]
        if scl_obs:
            result = scl_obs[-1].result
            if isinstance(result, dict) and result.get("scl"):
                print("\n=== Generated SCL (first lines) ===")
                for line in result["scl"].splitlines()[:25]:
                    print(f"  {line}")
                advertencias = result.get("advertencias") or []
                print("\n=== ADVERTENCIAS ===")
                for warning in advertencias:
                    print(f"  - {warning}")
            else:
                print("\n(generar_scl returned no SCL; see advertencias above)")

        print(f"\n=== Final Answer ===\n{run2.final_answer}")
        print(f"\n(truncated: {run2.truncated}, steps: {len(run2.steps)})")

    finally:
        await server.stop()
        print("\n[server] stopped")


if __name__ == "__main__":
    asyncio.run(main())
