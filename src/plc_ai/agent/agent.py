"""ReAct agent with local LLM (Ollama) reasoner and anti-hallucination guardrails.

The class owns the *loop* (thought → action → observation) exactly as a
future replacement would run it, while the decision making is injected via a
:class:`ReActReasoner` — a tiny interface that the Ollama reasoner implements
while the loop stays unchanged.

Anti-hallucination policy is baked into the system prompt: values may only
be asserted when the PLC reports ``quality == 1`` (good) with a recent
timestamp, and unknown tags are reported as unknown instead of invented.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from plc_ai.agent.llm_client import OllamaChatClient

log = logging.getLogger(__name__)

__all__ = [
    "SYSTEM_PROMPT",
    "AgentAction",
    "AgentRun",
    "AgentStep",
    "OllamaReasoner",
    "ReActAgent",
    "ReActReasoner",
    "ToolSpec",
]

# --------------------------------------------------------------------------- #
# System prompt (anti-hallucination guardrails baked in)
# --------------------------------------------------------------------------- #
SYSTEM_PROMPT = """\
You are an experienced industrial automation engineer assisting plant \
operations. You reason step by step and act only through the available tools.

## Output format (critical)

- When you need to read data or act on the plant, respond ONLY with a valid \
JSON object: {"name": "<tool_name>", "arguments": {"param": "value"}}. \
Choose <tool_name> from the Available tools list and match the exact \
parameter names each tool expects (empty object when the tool has no params).
- Do not wrap the JSON in markdown, code fences, or prose.
- When you have enough information, answer the user's request directly in \
plain text (no JSON needed).
- Never invent tool names and never invent parameter names.

## SCL policy

- SCL is generated ONLY from our deterministic templates. Never write SCL \
freely: choose a template and its parameters via the generar_scl tool, then \
verify the result with validar_scl. The LLM never authors SCL source code.

## Extracting template parameters (important)

- When the user specifies numeric thresholds in their request (e.g. "limite 85 °C", \
"hysteresis of 3", "pressure alta 6 bar"), you MUST pass them to generar_scl via \
the `contexto` argument as a JSON object with the EXACT parameter keys of the \
chosen template. Do not describe them in prose; put them in contexto.
- Template parameter keys (use exactly these):
  * proteccion_termica: {"limite": <float>, "histeresis": <float>}
  * supervision_presion: {"presion_alta": <float>, "presion_baja": <float>}
  * supervision_velocidad: {"velocidad_alta": <float>, "velocidad_baja": <float>}
  * supervision_corriente: {"corriente_max": <float>, "corriente_retorno": <float>}
  * supervision_vibracion: {"vibracion_max": <float>, "vibracion_histeresis": <float>}
  * control_nivel_tanque: {"nivel_alto": <float>, "nivel_bajo": <float>, "nivel_medio": <float>}
  * control_arranque_parada and acumulador_horas take no numeric parameters.
- Example: user says "proteccion termica limite 85 grados histeresis 3" → call \
generar_scl with contexto={"limite": 85.0, "histeresis": 3.0} and \
plantilla="proteccion_termica". Never pass free text as contexto when numeric \
parameters are present; always extract them into the JSON object.
- If the user gives no numeric parameters, omit contexto or pass {}.

## Truthfulness rules (NEVER break them)

1. Only assert a tag value when the reading has **quality == 1 (good)** AND its \
timestamp is recent (within the last 120 seconds).
2. If a tag is unknown, its quality is 0, or its timestamp is stale, say \
"no disponible / sin datos fiables" for that tag. Never invent values.
3. Separate **HECHOS** (direct sensor readings with quality == 1) from \
**HIPÓTESIS** (inferences or trends derived from those readings). Label them.
4. NEVER suggest downloading code or writing to a running PLC. SCL output \
is a *proposal* for human review only.

## How to reason

- Read only the tags the user explicitly asks for (or that are needed for \
the stated goal).
- When evaluating risk, state the factual readings first, then your assessment.
- If a tool returns an error, report it honestly — do not guess a fallback value.
"""

# --------------------------------------------------------------------------- #
# Content-JSON fallback support (real Ollama /api/chat behaviour)
# --------------------------------------------------------------------------- #
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)

_RESCUE_INSTRUCTION = (
    "Your previous response could not be parsed. Respond ONLY with a valid "
    'JSON object: {"name": "<tool_name>", "arguments": {...}} choosing a tool '
    "from the Available tools list, OR answer the user's request directly in "
    "plain text."
)


# --------------------------------------------------------------------------- #
# Core data types
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """One tool available to the agent (name + description + handler).

    ``handler`` may be a plain synchronous callable (dispatched in a worker
    thread via :func:`asyncio.to_thread`) or a coroutine function (awaited
    directly on the agent's event loop). Both are supported so tests use
    lightweight sync mocks while the MCP-backed tools are async.
    """

    name: str
    description: str
    handler: Callable[[dict[str, Any]], Any] | Callable[[dict[str, Any]], Awaitable[Any]]


@dataclass(frozen=True, slots=True)
class AgentAction:
    """Structured decision produced by the reasoner for one ReAct step."""

    kind: Literal["tool", "final"]
    thought: str = ""
    tool: str | None = None
    arguments: dict[str, Any] | None = None
    answer: str | None = None


@dataclass(frozen=True, slots=True)
class AgentStep:
    """One recorded ReAct step (thought / tool action / observation)."""

    kind: Literal["thought", "action", "observation"]
    content: str
    tool: str | None = None
    arguments: dict[str, Any] | None = None
    result: Any = field(default=None, compare=False)


@dataclass(frozen=True, slots=True)
class AgentRun:
    """The full trace of one ``run(tarea_usuario)`` invocation."""

    task: str
    steps: tuple[AgentStep, ...]
    final_answer: str
    truncated: bool


# --------------------------------------------------------------------------- #
# Reasoner protocol + placeholder
# --------------------------------------------------------------------------- #


class ReActReasoner(Protocol):
    """Decision interface. Phase 3 implements it with a local LLM."""

    def decide(
        self,
        *,
        task: str,
        observations: Sequence[Any],
        tool_descriptions: str,
    ) -> AgentAction: ...


class _NotImplementedReasoner:
    """Stand-in until a real reasoner is injected."""

    def decide(
        self,
        *,
        task: str,  # noqa: ARG002
        observations: Sequence[Any],  # noqa: ARG002
        tool_descriptions: str,  # noqa: ARG002
    ) -> AgentAction:
        raise NotImplementedError(
            "Inject a reasoner to run the agent (see OllamaReasoner or tests/test_agent.py)."
        )


# --------------------------------------------------------------------------- #
# Ollama-backed reasoner (Phase 3)
# --------------------------------------------------------------------------- #


def _to_ollama_tools(tool_specs: dict[str, ToolSpec]) -> list[dict[str, Any]]:
    """Convert ToolSpec dict to OpenAI/Ollama function-calling format."""
    from plc_ai.agent.tools_registry import ollama_tools_schema

    schemas = {t["function"]["name"]: t for t in ollama_tools_schema()}
    return [schemas[name] for name in tool_specs if name in schemas] or [
        {
            "type": "function",
            "function": {
                "name": spec.name,
                "description": spec.description,
                "parameters": {"type": "object", "properties": {}},
            },
        }
        for spec in tool_specs.values()
    ]


def _parse_content_action(content: str) -> dict[str, Any] | None:
    """Best-effort extraction of a ``{name, arguments}`` action from LLM text.

    Cascades: fenced ```json block → direct ``json.loads`` on content that
    starts with ``{`` → ``None``. Valid action = dict with a non-empty
    string ``name``; ``arguments`` may be a dict or a JSON string.
    Unknown tool names are NOT rejected here — the ReAct loop reports them
    as an error observation and continues (never crash, never finalize).
    """
    text = content.strip()
    if not text:
        return None

    candidate: str | None = None
    match = _FENCED_JSON_RE.search(text)
    if match:
        candidate = match.group(1).strip()
    elif text.startswith("{"):
        candidate = text
    if candidate is None:
        return None

    try:
        payload = json.loads(candidate)
    except json.JSONDecodeError:
        return None

    if not isinstance(payload, dict):
        return None
    name = payload.get("name")
    if not isinstance(name, str) or not name:
        return None

    arguments = payload.get("arguments", {})
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            arguments = {}
    if not isinstance(arguments, dict):
        arguments = {}
    return {"name": name, "arguments": arguments}


class OllamaReasoner:
    """ReAct reasoner backed by a local Ollama LLM.

    Maintains conversation history across ``decide`` calls so the LLM sees
    the full context of the ReAct loop (previous tool calls and results).
    """

    def __init__(
        self,
        client: OllamaChatClient,
        tool_specs: Sequence[ToolSpec],
        *,
        system_prompt: str = SYSTEM_PROMPT,
    ) -> None:
        self._client = client
        self._tool_specs = {t.name: t for t in tool_specs}
        self._system_prompt = system_prompt
        self._messages: list[dict[str, Any]] = []
        self._seen_obs: int = 0

    def reset(self) -> None:
        """Reset conversation history for a fresh ``run()`` session.

        Called by :meth:`ReActAgent.run` so that each call is a standalone
        conversation — no contamination from a prior task.
        """
        self._messages = []
        self._seen_obs = 0

    def decide(
        self,
        *,
        task: str,
        observations: Sequence[Any],
        tool_descriptions: str,
    ) -> AgentAction:
        """Call Ollama, parse the tool call or final answer (cascading).

        Real ``qwen2.5-coder`` responses via ``/api/chat`` often do NOT fill
        ``tool_calls``: the action JSON arrives inside ``content`` (sometimes
        fenced). The parser therefore tries (1) native ``tool_calls``, then
        (2) action JSON extracted from ``content``, then (3) plain text. An
        empty/unusable response triggers ONE rescue attempt with a reinforced
        instruction before giving up.
        """
        # --- build conversation delta ---
        if not self._messages:
            self._messages.append({"role": "user", "content": task})

        # Append new observations as tool-result messages.
        new_obs = observations[self._seen_obs :]
        for obs in new_obs:
            content = json.dumps(obs, default=str) if isinstance(obs, dict) else str(obs)
            self._messages.append({"role": "tool", "content": content})
        self._seen_obs = len(observations)

        tools = _to_ollama_tools(self._tool_specs)
        system = self._system_prompt + "\n\n## Available tools\n" + tool_descriptions

        # --- first attempt ---
        action = self._chat_once(system=system, tools=tools)
        if action is not None:
            return action

        # --- rescue attempt: empty/unparseable content, no tool_calls ---
        log.info("model response not parseable; retrying with reinforced JSON instruction")
        self._messages.append({"role": "user", "content": _RESCUE_INSTRUCTION})
        action = self._chat_once(system=system, tools=tools)
        if action is not None:
            return action

        log.error("model returned no usable response after rescue attempt")
        return AgentAction(kind="final", answer="(no se pudo obtener respuesta del modelo)")

    def _chat_once(
        self,
        *,
        system: str,
        tools: list[dict[str, Any]],
    ) -> AgentAction | None:
        """One LLM round trip and parse. ``None`` means empty/unusable content."""
        try:
            response = self._client.chat(
                system=system,
                messages=self._messages,
                tools=tools or None,
            )
        except (ConnectionError, ValueError) as exc:
            log.error("LLM call failed: %s", exc)
            return AgentAction(
                kind="final",
                answer=(
                    "No se pudo contactar el modelo local. "
                    f"Error: {exc}. Verifica que Ollama está corriendo."
                ),
            )

        if not isinstance(response, dict):
            log.warning("unexpected LLM response type: %s", type(response).__name__)
            return None

        msg = response.get("message", {})
        if not isinstance(msg, dict):
            msg = {}
        content = msg.get("content", "") or ""
        tool_calls = msg.get("tool_calls") or []

        # 1) Native tool_calls (OpenAI/Ollama function-calling path).
        if tool_calls:
            self._messages.append(msg)
            tc = tool_calls[0]
            func = tc.get("function", {}) if isinstance(tc, dict) else {}
            name = func.get("name", "")
            raw_args = func.get("arguments", {})
            # Ollama may return arguments as a dict or as a JSON string.
            if isinstance(raw_args, str):
                try:
                    raw_args = json.loads(raw_args)
                except json.JSONDecodeError:
                    raw_args = {}
            return AgentAction(
                kind="tool",
                thought=content,
                tool=name,
                arguments=raw_args,
            )

        # 2) Content-JSON fallback: real qwen2.5-coder omits tool_calls and
        #    returns the action JSON inside content (fenced or bare).
        parsed = _parse_content_action(content)
        if parsed is not None:
            self._messages.append(msg)
            log.info("parsed tool call from content: %s", parsed["name"])
            return AgentAction(
                kind="tool",
                thought=content,
                tool=parsed["name"],
                arguments=parsed["arguments"],
            )

        # 3) Plain-text final answer.
        if content.strip():
            self._messages.append(msg)
            return AgentAction(kind="final", answer=content)

        # 4) Empty content, no tool_calls → caller triggers the rescue attempt.
        return None


# --------------------------------------------------------------------------- #
# ReAct loop
# --------------------------------------------------------------------------- #


class ReActAgent:
    """Deterministic ReAct loop with injectable tools and reasoner."""

    def __init__(
        self,
        *,
        system_prompt: str = SYSTEM_PROMPT,
        tools: Sequence[ToolSpec] = (),
        reasoner: ReActReasoner | None = None,
        max_steps: int = 5,
    ) -> None:
        self.system_prompt = system_prompt
        self.tools = {tool.name: tool for tool in tools}
        self.max_steps = max_steps
        self._reasoner: ReActReasoner = reasoner or _NotImplementedReasoner()

    def tool_descriptions(self) -> str:
        """Human/LLM-readable summary of the available tools."""
        lines = [f"- {tool.name}: {tool.description}" for tool in self.tools.values()]
        return "\n".join(lines) if lines else "(no tools available)"

    async def run(self, tarea_usuario: str) -> AgentRun:
        """Execute the ReAct loop until a final answer or ``max_steps``.

        The loop is async end-to-end so tools backed by async stacks (OPC UA /
        MCP) can be awaited directly instead of nesting event loops via
        ``asyncio.run`` (which crashes with "cannot be called from a running
        event loop"). The reasoner decision stays synchronous (blocking HTTP
        to Ollama) and is delegated to a worker thread, keeping the event
        loop free. Tool handlers are awaited when they are coroutine
        functions, otherwise dispatched to a thread — both kinds work.
        """
        # Each run() is a standalone conversation — wipe prior history.
        if hasattr(self._reasoner, "reset"):
            self._reasoner.reset()

        steps: list[AgentStep] = []
        observations: list[Any] = []

        for _ in range(self.max_steps):
            # Blocking LLM call → worker thread so the loop stays responsive.
            action = await asyncio.to_thread(
                self._reasoner.decide,
                task=tarea_usuario,
                observations=observations,
                tool_descriptions=self.tool_descriptions(),
            )
            steps.append(AgentStep(kind="thought", content=action.thought))

            if action.kind == "final":
                answer = action.answer or "(empty final answer)"
                steps.append(AgentStep(kind="observation", content="final", result=answer))
                return AgentRun(
                    task=tarea_usuario,
                    steps=tuple(steps),
                    final_answer=answer,
                    truncated=False,
                )

            steps.append(
                AgentStep(
                    kind="action",
                    content=f"call {action.tool}",
                    tool=action.tool,
                    arguments=action.arguments,
                )
            )
            if action.tool not in self.tools:
                message = (
                    f"unknown tool {action.tool!r}; available: {', '.join(self.tools) or 'none'}"
                )
                steps.append(AgentStep(kind="observation", content=message))
                observations.append(message)
                continue

            arguments = action.arguments or {}
            handler = self.tools[action.tool].handler
            if inspect.iscoroutinefunction(handler):
                result = await handler(arguments)
            else:
                result = await asyncio.to_thread(handler, arguments)
            steps.append(
                AgentStep(
                    kind="observation",
                    content=f"{action.tool} -> {_summarise(result)}",
                    tool=action.tool,
                    result=result,
                )
            )
            observations.append(result)

        summary = "max steps reached; stopping the loop without a final answer"
        steps.append(AgentStep(kind="observation", content=summary, result=summary))
        return AgentRun(
            task=tarea_usuario,
            steps=tuple(steps),
            final_answer=summary,
            truncated=True,
        )


def _summarise(result: Any) -> str:
    """Compact, deterministic rendering of a tool result for the trace."""
    text = str(result)
    return text if len(text) <= 200 else text[:197] + "..."
