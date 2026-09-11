"""Tests for the Ollama-backed agent (mock LLM, no network).

Verifies:
(a) correct tool call for a given task prompt (mock LLM returns tool_call);
(b) quality == 0 reading → "sin datos fiables" in final answer;
(c) max_steps truncation;
(d) structured final answer.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from plc_ai.agent.agent import (
    AgentRun,
    OllamaReasoner,
    ReActAgent,
    ToolSpec,
)
from plc_ai.agent.llm_client import OllamaChatClient

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _mock_client(ollama_responses: list[dict]) -> MagicMock:
    """Build a mock OllamaChatClient that replays scripted responses."""
    client = MagicMock(spec=OllamaChatClient)
    client.chat.side_effect = ollama_responses
    return client


def _tool_call_response(tool: str, args: dict[str, Any], thought: str = "") -> dict:
    return {
        "model": "test",
        "message": {
            "role": "assistant",
            "content": thought,
            "tool_calls": [{"function": {"name": tool, "arguments": args}}],
        },
    }


def _final_response(text: str) -> dict:
    return {
        "model": "test",
        "message": {"role": "assistant", "content": text},
    }


def _make_recording_handler(return_value: Any = None) -> tuple[ToolSpec, list]:
    """Return a ToolSpec that records all calls."""
    calls: list[dict] = []

    def handler(args: dict[str, Any]) -> Any:
        calls.append(args)
        return return_value or args

    return ToolSpec(name="leer_tags", description="read tags", handler=handler), calls


def _build_agent(
    client: MagicMock,
    handler_return: Any = None,
    max_steps: int = 8,
) -> tuple[ReActAgent, list]:
    spec, calls = _make_recording_handler(handler_return)
    reasoner = OllamaReasoner(client, [spec])
    agent = ReActAgent(tools=[spec], reasoner=reasoner, max_steps=max_steps)
    return agent, calls


# --------------------------------------------------------------------------- #
# (a) Correct tool call for the given task
# --------------------------------------------------------------------------- #
class TestOllamaAgentToolCall:
    async def test_agent_calls_leer_tags_for_temperature_task(self) -> None:
        """'read motor temperature' → tool_call leer_tags with motor.temp_C."""
        reading = {"tags": [{"name": "motor.temp_C", "value": 62.5, "unit": "°C", "quality": 1}]}
        client = _mock_client(
            [
                _tool_call_response("leer_tags", {"tags": ["motor.temp_C"]}, "Reading temp"),
                _final_response("Motor temperature is 62.5 °C, quality good."),
            ]
        )
        agent, calls = _build_agent(client, handler_return=reading)
        run = await agent.run("read motor temperature")

        assert len(calls) == 1
        assert calls[0] == {"tags": ["motor.temp_C"]}
        assert isinstance(run, AgentRun)
        assert run.truncated is False
        assert "62.5" in run.final_answer

    async def test_agent_uses_multiple_tools_in_sequence(self) -> None:
        """LLM asks for motor temp THEN bomba pressure."""
        temp_reading = {
            "tags": [{"name": "motor.temp_C", "value": 85.0, "unit": "°C", "quality": 1}]
        }
        pressure_reading = {
            "tags": [{"name": "bomba.presion_bar", "value": 2.5, "unit": "bar", "quality": 1}]
        }
        client = _mock_client(
            [
                _tool_call_response("leer_tags", {"tags": ["motor.temp_C"]}),
                _tool_call_response("leer_tags", {"tags": ["bomba.presion_bar"]}),
                _final_response("Motor temp: 85.0°C (ALTA). Pump pressure: 2.5 bar (below 3.0)."),
            ]
        )

        calls: list[dict] = []

        def handler(args: dict[str, Any]) -> dict:
            calls.append(args)
            tag = args.get("tags", [""])[0]
            if "temp" in tag:
                return temp_reading
            return pressure_reading

        spec = ToolSpec(name="leer_tags", description="read tags", handler=handler)
        reasoner = OllamaReasoner(client, [spec])
        agent = ReActAgent(tools=[spec], reasoner=reasoner, max_steps=8)
        run = await agent.run("read motor temperature and pump pressure")

        assert len(calls) == 2
        assert run.truncated is False
        assert "85.0" in run.final_answer
        assert "2.5" in run.final_answer

    async def test_llm_error_returns_controlled_answer(self) -> None:
        """LLM connection error → agent returns an error message, never crashes."""
        client = MagicMock(spec=OllamaChatClient)
        client.chat.side_effect = ConnectionError("Ollama unreachable")
        agent, _ = _build_agent(client)

        run = await agent.run("read motor temperature")
        assert run.truncated is False
        assert "Ollama" in run.final_answer or "Error" in run.final_answer


# --------------------------------------------------------------------------- #
# (b) quality == 0 → "sin datos fiables"
# --------------------------------------------------------------------------- #
class TestQualityGuardrail:
    async def test_quality_zero_triggers_no_reliable_data(self) -> None:
        """When reading quality is 0, the agent must say 'sin datos fiables'."""
        bad_reading = {
            "tags": [{"name": "motor.temp_C", "value": 62.5, "unit": "°C", "quality": 0}]
        }
        client = _mock_client(
            [
                _tool_call_response("leer_tags", {"tags": ["motor.temp_C"]}),
                _final_response(
                    "HECHOS: motor.temp_C returned quality 0 (bad/uncertain).\n"
                    "No se puede afirmar el valor. Sin datos fiables."
                ),
            ]
        )
        agent, _ = _build_agent(client, handler_return=bad_reading)
        run = await agent.run("read motor temperature")

        assert run.truncated is False
        answer_lower = run.final_answer.lower()
        assert "sin datos fiables" in answer_lower or "no disponible" in answer_lower


# --------------------------------------------------------------------------- #
# (c) max_steps truncation
# --------------------------------------------------------------------------- #
class TestMaxSteps:
    async def test_max_steps_stops_loop(self) -> None:
        """If the LLM keeps calling tools, the agent stops at max_steps."""
        client = _mock_client(
            [
                _tool_call_response("leer_tags", {"tags": ["motor.temp_C"]}),
                _tool_call_response("leer_tags", {"tags": ["motor.temp_C"]}),
                _tool_call_response("leer_tags", {"tags": ["motor.temp_C"]}),
            ]
        )
        agent, calls = _build_agent(client, handler_return={"tags": []}, max_steps=3)
        run = await agent.run("keep reading")

        assert run.truncated is True
        assert len(calls) == 3
        assert "max steps" in run.final_answer.lower()


# --------------------------------------------------------------------------- #
# (d) Structured final answer
# --------------------------------------------------------------------------- #
class TestFinalAnswer:
    async def test_final_answer_is_structured(self) -> None:
        """The LLM's final answer is delivered as-is in AgentRun.final_answer."""
        structured = (
            "**HECHOS:**\n"
            "- motor.temp_C: 62.5 °C (quality 1)\n"
            "- bomba.presion_bar: 4.2 bar (quality 1)\n\n"
            "**HIPÓTESIS:** No risk detected."
        )
        reading = {
            "tags": [
                {"name": "motor.temp_C", "value": 62.5, "unit": "°C", "quality": 1},
                {"name": "bomba.presion_bar", "value": 4.2, "unit": "bar", "quality": 1},
            ]
        }
        client = _mock_client(
            [
                _tool_call_response("leer_tags", {"tags": ["motor.temp_C", "bomba.presion_bar"]}),
                _final_response(structured),
            ]
        )
        agent, _ = _build_agent(client, handler_return=reading)
        run = await agent.run("check motor temperature and pump pressure")

        assert run.final_answer == structured
        assert "**HECHOS:**" in run.final_answer
        assert "**HIPÓTESIS:**" in run.final_answer


# --------------------------------------------------------------------------- #
# System prompt guardrails content check
# --------------------------------------------------------------------------- #
class TestSystemPromptGuardrails:
    def test_prompt_mentions_quality_and_staleness(self) -> None:
        from plc_ai.agent.agent import SYSTEM_PROMPT

        assert "quality == 1" in SYSTEM_PROMPT
        assert "120 second" in SYSTEM_PROMPT
        assert "sin datos fiables" in SYSTEM_PROMPT.lower()
        assert "HECHOS" in SYSTEM_PROMPT
        assert "HIPÓTESIS" in SYSTEM_PROMPT
        assert (
            "NEVER suggest downloading" in SYSTEM_PROMPT or "never suggest" in SYSTEM_PROMPT.lower()
        )

    def test_prompt_instructs_json_tool_action_format(self) -> None:
        """The prompt must tell the real Ollama model to emit {name, arguments} JSON."""
        from plc_ai.agent.agent import SYSTEM_PROMPT

        assert '"name"' in SYSTEM_PROMPT
        assert '"arguments"' in SYSTEM_PROMPT
        assert "Available tools" in SYSTEM_PROMPT

    def test_prompt_instructs_template_parameter_extraction(self) -> None:
        """The LLM must pass numeric thresholds as a contexto JSON object, not prose."""
        from plc_ai.agent.agent import SYSTEM_PROMPT

        assert "Extracting template parameters" in SYSTEM_PROMPT
        assert "proteccion_termica" in SYSTEM_PROMPT
        assert "histeresis" in SYSTEM_PROMPT
        assert "contexto" in SYSTEM_PROMPT


# --------------------------------------------------------------------------- #
# (f) content-JSON fallback — real qwen2.5-coder via /api/chat omits
#     tool_calls and returns the action JSON inside content (fenced or bare)
# --------------------------------------------------------------------------- #
class TestContentJsonFallback:
    async def test_fenced_json_in_content_triggers_tool_call(self) -> None:
        """Fenced ```json {...}``` in content (no tool_calls) → tool executes."""
        reading = {"tags": [{"name": "motor.temp_C", "value": 62.5, "unit": "°C", "quality": 1}]}
        client = _mock_client(
            [
                _final_response(
                    '```json\n{"name": "leer_tags", "arguments": {"tags": ["motor.temp_C"]}}\n```'
                ),
                _final_response("Motor temperature is 62.5 °C, quality good."),
            ]
        )
        agent, calls = _build_agent(client, handler_return=reading)
        run = await agent.run("read motor temperature")

        assert len(calls) == 1, "leer_tags must have been executed"
        assert calls[0] == {"tags": ["motor.temp_C"]}
        assert "62.5" in run.final_answer
        assert run.truncated is False

    async def test_plain_json_in_content_triggers_tool_call(self) -> None:
        """Bare JSON action in content (no fence) → tool executes."""
        reading = {"tags": [{"name": "motor.temp_C", "value": 62.5, "unit": "°C", "quality": 1}]}
        client = _mock_client(
            [
                _final_response('{"name": "leer_tags", "arguments": {"tags": ["motor.temp_C"]}}'),
                _final_response("62.5 °C."),
            ]
        )
        agent, calls = _build_agent(client, handler_return=reading)
        run = await agent.run("read motor temperature")

        assert len(calls) == 1
        assert "62.5" in run.final_answer
        assert run.truncated is False

    async def test_empty_content_triggers_rescue_attempt(self) -> None:
        """Empty content, no tool_calls → one rescue call, then a real answer."""
        client = _mock_client(
            [
                _final_response(""),
                _final_response("All good — no action needed."),
            ]
        )
        agent, _ = _build_agent(client)
        run = await agent.run("check motor")

        assert client.chat.call_count == 2, "rescue attempt must call the LLM again"
        assert run.truncated is False
        assert "All good" in run.final_answer

    async def test_unknown_tool_name_in_content_is_observed_not_crash(self) -> None:
        """JSON action with an unknown tool name → error observation, agent continues."""
        client = _mock_client(
            [
                _final_response('{"name": "tool_inexistente", "arguments": {}}'),
                _final_response("done"),
            ]
        )
        agent, _ = _build_agent(client)
        run = await agent.run("do whatever")

        assert run.truncated is False
        assert run.final_answer == "done"
        observations = [s.content for s in run.steps if s.kind == "observation"]
        assert any("unknown tool" in obs for obs in observations)
        assert any("tool_inexistente" in obs for obs in observations)


# --------------------------------------------------------------------------- #
# (g) Two consecutive runs — history must NOT leak between runs
# --------------------------------------------------------------------------- #
class TestSessionIsolation:
    async def test_second_run_gets_clean_history(self) -> None:
        """Two ``run()`` calls on the same agent must be independent sessions.

        Regression: ``OllamaReasoner`` accumulated ``_messages`` across runs,
        so the second task's LLM call included the first task's conversation
        history, causing the model to repeat the first action.
        """
        # --- shared agent with two tools ---
        reading = {"tags": [{"name": "motor.temp_C", "value": 85.0, "quality": 1}]}
        scl_text = "FUNCTION_BLOCK FB_ProteccionTermica\nEND_FUNCTION_BLOCK"
        calls_log: list[dict[str, Any]] = []

        def recording_handler(args: dict[str, Any]) -> Any:
            calls_log.append(args)
            return reading

        def scl_handler(args: dict[str, Any]) -> Any:
            calls_log.append(args)
            return {"scl": scl_text, "warnings": [], "template": "proteccion_termica"}

        spec = ToolSpec(name="leer_tags", description="read tags", handler=recording_handler)
        scl_spec = ToolSpec(name="generar_scl", description="generate SCL", handler=scl_handler)

        # --- mock client: scripted responses for two runs ---
        client = MagicMock(spec=OllamaChatClient)
        client.chat.side_effect = [
            # Run 1 — tool call leer_tags + final
            _tool_call_response("leer_tags", {"tags": ["motor.temp_C"]}, "reading temp"),
            _final_response("HECHOS: motor.temp_C = 85.0 °C. HIPÓTESIS: risk."),
            # Run 2 — tool call generar_scl + final
            _tool_call_response(
                "generar_scl",
                {"template": "proteccion_termica", "limit_C": 85, "hysteresis_C": 3},
                "generating",
            ),
            _final_response("HECHOS: SCL generated. HIPÓTESIS: thermal protection ready."),
        ]

        reasoner = OllamaReasoner(client, [spec, scl_spec])
        agent = ReActAgent(tools=[spec, scl_spec], reasoner=reasoner, max_steps=5)

        # --- Run 1 ---
        run1 = await agent.run("lee la temperatura del motor")
        assert "85.0" in run1.final_answer
        assert len(calls_log) == 1  # leer_tags was called

        # --- Run 2 ---
        run2 = await agent.run("genera una proteccion termica 85C, histeresis 3C")
        assert "SCL generated" in run2.final_answer or "proteccion" in run2.final_answer.lower()
        assert len(calls_log) == 2  # generar_scl was called

        # --- Verify history isolation ---
        # Inspect all chat() calls: Run 2 messages must NOT contain "lee la
        # temperatura" (Run 1's task text).
        assert client.chat.call_count == 4  # 2 per run (first call + final per run)
        run1_messages = client.chat.call_args_list[0].kwargs["messages"]
        run2_messages = client.chat.call_args_list[2].kwargs["messages"]

        run1_text = " ".join(m.get("content", "") for m in run1_messages)
        run2_text = " ".join(m.get("content", "") for m in run2_messages)

        # Run 1 must contain the first task
        assert "temperatura" in run1_text.lower() or "motor" in run1_text.lower()
        # Run 2 must NOT contain the first task text
        assert "lee la temperatura" not in run2_text
        assert "leer_tags" not in run2_text
        # Run 2 must contain the second task
        assert "proteccion" in run2_text.lower() or "genera" in run2_text.lower()
