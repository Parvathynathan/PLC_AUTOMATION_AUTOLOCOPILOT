"""Tests for the Phase 3-prep ReAct agent (no LLM, no network).

Verifies that:
- the ``ReActAgent`` calls the correct tool with the correct arguments;
- ``final_answer`` is returned when the reasoner requests it;
- ``max_steps`` truncates correctly;
- an unknown tool is handled gracefully as an observation;
- no reasoner raises ``NotImplementedError`` (Phase 3 placeholder);
- async tool handlers are awaited on the agent's loop (no nested
  ``asyncio.run``) and sync handlers still work via worker threads;
- ``SYSTEM_PROMPT`` enforces the anti-hallucination rule.

pytest-asyncio (``asyncio_mode = auto``) runs the ``async def`` tests.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

import pytest

from plc_ai.agent.agent import (
    SYSTEM_PROMPT,
    AgentAction,
    AgentRun,
    ReActAgent,
    ToolSpec,
)

# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


class ScriptedReasoner:
    """Reasoner that replays a predetermined list of actions."""

    def __init__(self, actions: Sequence[AgentAction]) -> None:
        self._actions = list(actions)
        self._index = 0

    def decide(
        self,
        *,
        task: str,  # noqa: ARG002
        observations: Sequence[Any],  # noqa: ARG002
        tool_descriptions: str,  # noqa: ARG002
    ) -> AgentAction:
        if self._index >= len(self._actions):
            return AgentAction(kind="final", answer="(exhausted)")
        action = self._actions[self._index]
        self._index += 1
        return action


class RecordingHandler:
    """Mock tool handler that records every invocation."""

    def __init__(self, return_value: Any = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._return_value = return_value

    def __call__(self, arguments: dict[str, Any]) -> Any:
        self.calls.append(arguments)
        return self._return_value


def _make_agent(
    handler: RecordingHandler,
    actions: Sequence[AgentAction],
    max_steps: int = 5,
) -> ReActAgent:
    return ReActAgent(
        tools=[
            ToolSpec(name="leer_tags", description="read PLC tags", handler=handler),
            ToolSpec(name="leer_estado", description="PLC health", handler=handler),
        ],
        reasoner=ScriptedReasoner(actions),
        max_steps=max_steps,
    )


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #


class TestReActAgent:
    async def test_calls_correct_tool_with_args(self) -> None:
        handler = RecordingHandler(return_value={"tags": [{"value": 72.1}]})
        actions = [
            AgentAction(
                kind="tool",
                thought="I need the motor temperature",
                tool="leer_tags",
                arguments={"tags": ["motor.temp_C"]},
            ),
            AgentAction(kind="final", answer="Motor temperature is 72.1 °C"),
        ]
        run = await _make_agent(handler, actions).run("lee la temperatura del motor")

        assert len(handler.calls) == 1
        assert handler.calls[0] == {"tags": ["motor.temp_C"]}
        assert isinstance(run, AgentRun)
        assert run.final_answer == "Motor temperature is 72.1 °C"
        assert run.truncated is False

    async def test_steps_kinds_are_correct(self) -> None:
        handler = RecordingHandler(return_value={"mode": "SIMULATOR"})
        actions = [
            AgentAction(kind="tool", thought="check mode", tool="leer_estado", arguments={}),
            AgentAction(kind="final", answer="running"),
        ]
        run = await _make_agent(handler, actions).run("what is the PLC mode?")
        kinds = [step.kind for step in run.steps]
        assert kinds == ["thought", "action", "observation", "thought", "observation"]

    async def test_final_answer_with_tool_result(self) -> None:
        handler = RecordingHandler(
            return_value={"plc": "sim", "mode": "SIMULATOR", "uptime_s": 1.2}
        )
        actions = [
            AgentAction(kind="tool", thought="read status", tool="leer_estado", arguments={}),
            AgentAction(kind="final", answer="PLC is a simulator"),
        ]
        run = await _make_agent(handler, actions).run("check status")
        assert run.final_answer == "PLC is a simulator"

    async def test_max_steps_truncates(self) -> None:
        handler = RecordingHandler(return_value={"tags": []})
        actions = [AgentAction(kind="tool", thought="", tool="leer_tags", arguments={})] * 10
        run = await _make_agent(handler, actions, max_steps=3).run("keep reading")
        assert run.truncated is True
        assert len(handler.calls) == 3

    async def test_unknown_tool_observed_continues_loop(self) -> None:
        handler = RecordingHandler(return_value=42)
        actions = [
            AgentAction(kind="tool", thought="", tool="no_such_tool", arguments={}),
            AgentAction(kind="final", answer="OK"),
        ]
        run = await _make_agent(handler, actions, max_steps=3).run("do something")
        assert len(handler.calls) == 0
        observation_steps = [s for s in run.steps if s.kind == "observation"]
        assert any("unknown tool" in step.content for step in observation_steps)

    async def test_no_reasoner_raises(self) -> None:
        agent = ReActAgent(tools=[ToolSpec("x", "y", lambda a: None)])
        with pytest.raises(NotImplementedError, match="Inject a reasoner"):
            await agent.run("hello")

    def test_tool_descriptions_lists_all_tools(self) -> None:
        handler = RecordingHandler()
        agent = _make_agent(handler, [])
        desc = agent.tool_descriptions()
        assert "leer_tags" in desc
        assert "leer_estado" in desc

    def test_system_prompt_enforces_quality_constraint(self) -> None:
        assert "quality" in SYSTEM_PROMPT.lower()
        assert "good" in SYSTEM_PROMPT.lower()
        assert "invent" in SYSTEM_PROMPT.lower() or "never" in SYSTEM_PROMPT.lower()


# --------------------------------------------------------------------------- #
# Async/sync tool handler compatibility (regression: nested asyncio.run crash)
# --------------------------------------------------------------------------- #
class TestToolHandlerDispatch:
    async def test_async_tool_handler_is_awaited_without_runtime_error(self) -> None:
        """An async tool handler runs on the agent's loop — no RuntimeError.

        Regression for the real-e2e crash: tool handlers that called
        ``asyncio.run()`` inside a running loop raised
        "Cannot run the event loop while another loop is running".
        """
        calls: list[dict[str, Any]] = []

        async def async_handler(arguments: dict[str, Any]) -> dict[str, Any]:
            await asyncio.sleep(0.01)
            calls.append(arguments)
            return {"tags": [{"name": "motor.temp_C", "value": 70.0, "quality": 1}]}

        spec = ToolSpec(name="leer_tags", description="read tags", handler=async_handler)
        actions = [
            AgentAction(
                kind="tool",
                thought="read",
                tool="leer_tags",
                arguments={"tags": ["motor.temp_C"]},
            ),
            AgentAction(kind="final", answer="async tool ran OK"),
        ]
        agent = ReActAgent(tools=[spec], reasoner=ScriptedReasoner(actions), max_steps=5)

        run = await agent.run("read motor")

        assert len(calls) == 1
        assert calls[0] == {"tags": ["motor.temp_C"]}
        assert run.final_answer == "async tool ran OK"
        assert run.truncated is False

    async def test_sync_tool_handler_still_works_via_worker_thread(self) -> None:
        """A plain sync handler keeps working (dispatched via to_thread)."""
        handler = RecordingHandler(return_value={"tags": [{"value": 3.3}]})
        actions = [
            AgentAction(
                kind="tool",
                thought="read",
                tool="leer_tags",
                arguments={"tags": ["motor.vib_mm_s"]},
            ),
            AgentAction(kind="final", answer="sync tool ran OK"),
        ]
        agent = _make_agent(handler, actions)

        run = await agent.run("read vibration")

        assert len(handler.calls) == 1
        assert handler.calls[0] == {"tags": ["motor.vib_mm_s"]}
        assert run.final_answer == "sync tool ran OK"
        assert run.truncated is False
