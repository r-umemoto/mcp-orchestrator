"""Antigravity CLI (`agy`) execution backend using existing OAuth account quota."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from mcp_orchestrator.backends.base import AgentBackend, BackendRequest, BackendResult

logger = logging.getLogger(__name__)

# Strict allow-list of permitted executable paths for least-privilege command execution
ALLOWED_AGY_BINARIES = frozenset(
    {
        "/usr/local/bin/agy",
        "/usr/bin/agy",
    }
)


class AgyCliBackend(AgentBackend):
    """Runs tasks in clean, isolated sessions via `agy --print` subprocess."""

    name = "agy_cli"

    def __init__(self, binary_path: str | None = None) -> None:
        candidate = (binary_path or os.getenv("MCP_AGY_CLI_PATH", "/usr/local/bin/agy")).strip()
        if candidate not in ALLOWED_AGY_BINARIES:
            raise ValueError(
                f"Configured agy binary path is not in the allow-list: {sorted(ALLOWED_AGY_BINARIES)}"
            )
        self._binary_path = candidate

    async def run(self, request: BackendRequest) -> BackendResult:
        if not Path(self._binary_path).is_file():
            raise RuntimeError(
                f"agy CLI binary not found at {self._binary_path}. "
                "Start with `-f compose.yaml -f compose.agy-cli.yaml` to mount the host agy CLI."
            )

        # Map orchestrator mode to agy CLI mode:
        #   read_only -> plan (no edits/commands)
        #   write     -> accept-edits (permits edits inside the target workspace)
        cli_mode = "accept-edits" if request.mode == "write" else "plan"

        scoped_prompt = (
            f"{request.system_instructions}\n\n"
            f"Task title: {request.title}\n"
            f"Execution mode: {request.mode}\n\n"
            f"Instructions:\n{request.prompt}"
        )

        cmd = [
            self._binary_path,
            "--print",
            scoped_prompt,
            "--output-format",
            "text",
            "--mode",
            cli_mode,
            "--disable-slash-commands",
        ]

        logger.info(
            "Starting isolated agy CLI session for task %s (mode=%s, workspace=%s)",
            request.task_id,
            cli_mode,
            request.workspace,
        )

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(request.workspace),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        try:
            stdout_bytes, stderr_bytes = await proc.communicate()
        except asyncio.CancelledError:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except TimeoutError:
                proc.kill()
            raise

        stdout_text = stdout_bytes.decode("utf-8", errors="replace").strip()
        stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()

        if proc.returncode != 0:
            logger.error(
                "agy CLI exited with code %s for task %s: %s",
                proc.returncode,
                request.task_id,
                stderr_text[:500],
            )
            raise RuntimeError(f"agy CLI exited with status {proc.returncode}.")

        return BackendResult(output=stdout_text)
