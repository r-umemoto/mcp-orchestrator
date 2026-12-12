"""Antigravity Python SDK (google-antigravity) execution backend."""

from __future__ import annotations

import logging

from mcp_orchestrator.backends.base import AgentBackend, BackendRequest, BackendResult

logger = logging.getLogger(__name__)


class AgyBackend(AgentBackend):
    """Runs tasks in clean, isolated sessions via the Antigravity Python SDK."""

    name = "agy"

    async def run(self, request: BackendRequest) -> BackendResult:
        try:
            from google.antigravity import Agent, CapabilitiesConfig, LocalAgentConfig
        except ImportError as exc:
            raise RuntimeError(
                "google-antigravity SDK is not installed. "
                "Install it with `pip install google-antigravity` or build with INSTALL_AGY_SDK=true."
            ) from exc

        config_kwargs: dict = {
            "system_instructions": request.system_instructions,
        }
        # Principle of least privilege: SDK defaults to read-only unless write is explicitly enabled.
        if request.mode == "write":
            config_kwargs["capabilities"] = CapabilitiesConfig()

        config = LocalAgentConfig(**config_kwargs)

        scoped_prompt = (
            f"Target workspace directory: {request.workspace}\n"
            f"Execution mode: {request.mode}\n"
            f"Task title: {request.title}\n\n"
            f"Instructions:\n{request.prompt}"
        )

        logger.info(
            "Starting isolated Agy session for task %s (mode=%s, workspace=%s)",
            request.task_id,
            request.mode,
            request.workspace,
        )

        chunks: list[str] = []
        async with Agent(config) as agent:
            response = await agent.chat(scoped_prompt)
            async for token in response:
                chunks.append(str(token))

        return BackendResult(output="".join(chunks).strip())
