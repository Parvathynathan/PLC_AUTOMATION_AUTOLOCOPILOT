"""plc_ai — PLC AI Diagnostic & Code Agent.

Two-layer open-source system for industrial PLCs:

- Layer 1 (monitoring): OPC UA client + simulator feeding an MCP server.
- Layer 2 (code generation): SCL (IEC 61131-3) generation with a local LLM,
  syntactic validation and a mandatory human review gate.

This package is the Phase 1 core: the OPC UA simulator and client.
"""

from plc_ai.opcua_client import OpcUaClient, TagReadError, TagReading

__all__ = ["OpcUaClient", "TagReading", "TagReadError"]

__version__ = "0.1.0"
