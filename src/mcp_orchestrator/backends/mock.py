"""Mock execution backend for offline smoke testing and CI."""

from __future__ import annotations

import asyncio

from mcp_orchestrator.backends.base import AgentBackend, BackendRequest, BackendResult


class MockBackend(AgentBackend):
    """Simulates an isolated async agent session without external network calls."""

    name = "mock"

    def __init__(self, delay_seconds: float = 0.1) -> None:
        self._delay_seconds = delay_seconds

    async def run(self, request: BackendRequest) -> BackendResult:
        if self._delay_seconds > 0:
            await asyncio.sleep(self._delay_seconds)
        summary = (
            f"[mock-agy] Completed '{request.title}' in isolated session.\n"
            f"- Workspace: {request.workspace}\n"
            f"- Mode: {request.mode}\n"
            f"- Prompt length: {len(request.prompt)} chars"
        )
        return BackendResult(output=summary)
