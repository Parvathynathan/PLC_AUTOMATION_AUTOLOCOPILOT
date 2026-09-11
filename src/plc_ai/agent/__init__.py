"""Local LLM agent layer.

Phase 3 ships the :class:`OllamaReasoner` (local Ollama LLM) and the
complete ReAct loop with anti-hallucination guardrails baked into the
system prompt.
"""

from __future__ import annotations

from plc_ai.agent.agent import (
    SYSTEM_PROMPT,
    AgentAction,
    AgentRun,
    AgentStep,
    OllamaReasoner,
    ReActAgent,
    ReActReasoner,
    ToolSpec,
)
from plc_ai.agent.llm_client import OllamaChatClient

__all__ = [
    "SYSTEM_PROMPT",
    "AgentAction",
    "AgentRun",
    "AgentStep",
    "OllamaChatClient",
    "OllamaReasoner",
    "ReActAgent",
    "ReActReasoner",
    "ToolSpec",
]
