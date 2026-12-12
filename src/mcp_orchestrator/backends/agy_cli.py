"""Antigravity CLI (`agy`) execution backend using existing OAuth account quota."""

from __future__ import annotations

import asyncio
import json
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

# Strict allow-list of auth profile HOME directories inside the container
PROFILE_HOME_DIRS: dict[str, str] = {
    "personal": "/home/appuser-personal",
    "gcp": "/home/appuser-gcp",
    "default": "/home/appuser",
}


def _extract_stream_json_response(raw_stdout: str) -> tuple[str, str | None]:
    """Parse NDJSON output from `agy --output-format stream-json`.

    Returns (final_text, conversation_id).
    """
    final_response = ""
    deltas: list[str] = []
    conversation_id: str | None = None

    for line in raw_stdout.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue

        if not conversation_id and isinstance(event.get("conversation_id"), str):
            conversation_id = event["conversation_id"]

        ev_type = event.get("event")
        if ev_type == "result" and isinstance(event.get("result"), dict):
            res = event["result"]
            if isinstance(res.get("response"), str) and res["response"].strip():
                final_response = res["response"].strip()
        elif ev_type == "step_update" and isinstance(event.get("step_update"), dict):
            delta = event["step_update"].get("text_delta")
            if isinstance(delta, str):
                deltas.append(delta)

    if final_response:
        return final_response, conversation_id
    return "".join(deltas).strip(), conversation_id


class AgyCliBackend(AgentBackend):
    """Runs tasks in clean, isolated sessions via `agy --print --output-format stream-json`."""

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

        mode_guard = (
            "IMPORTANT: You are in READ-ONLY mode. Do NOT modify, create, or delete any files, "
            "and do NOT run mutating commands."
            if request.mode == "read_only"
            else "You are in WRITE mode within the target workspace."
        )

        scoped_prompt = (
            f"{request.system_instructions}\n"
            f"{mode_guard}\n\n"
            f"Task title: {request.title}\n"
            f"Execution mode: {request.mode}\n\n"
            f"Instructions:\n{request.prompt}"
        )

        # Non-interactive print mode requires --dangerously-skip-permissions inside the container
        # so tool calls do not hang waiting for interactive TTY approval.
        # Container isolation (non-root user + mounted workspace boundary) bounds the blast radius.
        cmd = [
            self._binary_path,
            "--print",
            scoped_prompt,
            "--output-format",
            "stream-json",
            "--dangerously-skip-permissions",
            "--disable-slash-commands",
        ]

        profile_key = request.profile if request.profile in PROFILE_HOME_DIRS else "personal"
        profile_home = PROFILE_HOME_DIRS[profile_key]
        if not Path(profile_home, ".gemini", "antigravity-cli").exists():
            # Fallback to default home if profile-specific mount is not configured
            profile_home = PROFILE_HOME_DIRS["default"]

        logger.info(
            "Starting isolated agy CLI session for task %s (mode=%s, profile=%s, workspace=%s)",
            request.task_id,
            request.mode,
            profile_key,
            request.workspace,
        )

        env = os.environ.copy()
        env["HOME"] = profile_home

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(request.workspace),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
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

        stdout_text = stdout_bytes.decode("utf-8", errors="replace")
        stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()

        if proc.returncode != 0:
            logger.error(
                "agy CLI exited with code %s for task %s: %s",
                proc.returncode,
                request.task_id,
                stderr_text[:500],
            )
            raise RuntimeError(f"agy CLI exited with status {proc.returncode}.")

        output, conv_id = _extract_stream_json_response(stdout_text)
        logger.info(
            "Completed agy CLI session for task %s (conversation_id=%s, output_chars=%d)",
            request.task_id,
            conv_id,
            len(output),
        )
        if not output:
            raise RuntimeError("agy CLI completed without returning any response text.")

        return BackendResult(output=output)
