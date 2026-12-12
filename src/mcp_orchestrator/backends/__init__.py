"""Execution backends for dispatching isolated AI sessions."""

from mcp_orchestrator.backends.base import AgentBackend, BackendRequest, BackendResult
from mcp_orchestrator.backends.agy import AgyBackend
from mcp_orchestrator.backends.agy_cli import AgyCliBackend
from mcp_orchestrator.backends.mock import MockBackend

__all__ = [
    "AgentBackend",
    "BackendRequest",
    "BackendResult",
    "AgyBackend",
    "AgyCliBackend",
    "MockBackend",
]
