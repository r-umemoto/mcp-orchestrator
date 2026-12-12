"""FastMCP Streamable HTTP server for local-LLM-to-Agy orchestration."""

from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager
import logging
from typing import Any

import uvicorn
from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from starlette.middleware import Middleware

from mcp_orchestrator.backends import AgyBackend, AgyCliBackend, AgentBackend, MockBackend
from mcp_orchestrator.config import AppConfig, load_config
from mcp_orchestrator.security import SecurityMiddleware, load_auth_token
from mcp_orchestrator.task_manager import TaskManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)


def build_backend(backend_name: str) -> AgentBackend:
    normalized = backend_name.strip().lower()
    if normalized == "agy":
        return AgyBackend()
    if normalized == "agy_cli":
        return AgyCliBackend()
    if normalized == "mock":
        return MockBackend()
    raise ValueError(f"Unsupported backend: {backend_name!r}. Use 'agy', 'agy_cli', or 'mock'.")


def create_mcp_server(
    config: AppConfig,
    task_manager: TaskManager,
    *,
    fixed_profile: str | None = None,
) -> MCPServer:
    suffix = f"-{fixed_profile}" if fixed_profile else ""
    mcp = MCPServer(
        name=f"mcp-orchestrator{suffix}",
        instructions=(
            "You are a local orchestrator delegating heavy coding, PR review, and "
            "investigation tasks to clean, isolated cloud AI sessions (Agy). "
            "Use list_workspaces to inspect available repositories, start_task to launch "
            "an asynchronous isolated session, list_tasks to see running/completed jobs, "
            "and get_task_result to retrieve results."
        ),
    )

    @mcp.tool()
    def list_workspaces() -> dict[str, Any]:
        """List available project workspaces mounted on the orchestrator server."""
        return {
            "workspaces_root": str(config.workspaces_root),
            "workspaces": config.list_workspaces(),
        }

    @mcp.tool()
    async def start_task(
        title: str,
        prompt: str,
        workspace: str = "",
        mode: str = "",
        timeout_seconds: int = 0,
        profile: str = "",
    ) -> dict[str, Any]:
        """Start an isolated cloud AI (Agy) session asynchronously in the background.

        Args:
            title: Short human-readable task title (e.g. 'Review PR #42').
            prompt: Clear instructions, file paths, PR numbers, and acceptance criteria.
            workspace: Relative directory name under workspaces_root (empty for root).
            mode: 'read_only' or 'write' (empty uses server default).
            timeout_seconds: Optional per-task timeout in seconds (0 uses server default, max 7200).
            profile: Auth profile: 'personal' (Google Account / Gemini Pro) or 'gcp' (Google Cloud Project). Empty uses server default.
        """
        effective_profile = fixed_profile or profile or None
        try:
            record = await task_manager.start_task(
                title=title,
                prompt=prompt,
                workspace=workspace or None,
                mode=mode or None,
                timeout_seconds=timeout_seconds if timeout_seconds > 0 else None,
                profile=effective_profile,
            )
        except ValueError as exc:
            return {"error": str(exc)}
        return {
            "task_id": record.task_id,
            "title": record.title,
            "workspace": record.workspace,
            "mode": record.mode,
            "profile": effective_profile or config.tasks.default_profile,
            "backend": record.backend,
            "status": record.status,
            "message": (
                "Task started in an isolated background session. "
                "Use list_tasks or get_task_result to check progress and retrieve output."
            ),
        }

    @mcp.tool()
    def list_tasks(status: str = "", limit: int = 20) -> dict[str, Any]:
        """List recent background tasks and their current statuses.

        Args:
            status: Optional filter ('queued', 'running', 'completed', 'failed', 'cancelled').
            limit: Maximum number of tasks to return (1-100).
        """
        try:
            records = task_manager.list_tasks(status=status or None, limit=limit)
        except ValueError as exc:
            return {"error": str(exc)}
        return {
            "tasks": [
                {
                    "task_id": r.task_id,
                    "title": r.title,
                    "workspace": r.workspace,
                    "mode": r.mode,
                    "status": r.status,
                    "created_at": r.created_at,
                    "updated_at": r.updated_at,
                }
                for r in records
            ]
        }

    @mcp.tool()
    def get_task_result(task_id: str, max_chars: int = 0) -> dict[str, Any]:
        """Retrieve the status and output summary of a previously started task.

        Args:
            task_id: The task ID returned by start_task or list_tasks.
            max_chars: Optional maximum output characters (0 uses server default).
        """
        record = task_manager.get_task(task_id)
        if record is None:
            return {"error": "Task not found."}

        limit = max_chars if max_chars > 0 else config.tasks.max_result_preview_chars
        output = record.result
        truncated = False
        if output and len(output) > limit:
            output = output[:limit] + "\n...[truncated]"
            truncated = True

        return {
            "task_id": record.task_id,
            "title": record.title,
            "workspace": record.workspace,
            "mode": record.mode,
            "status": record.status,
            "created_at": record.created_at,
            "updated_at": record.updated_at,
            "result": output,
            "truncated": truncated,
            "error": record.error,
        }

    @mcp.tool()
    def cancel_task(task_id: str) -> dict[str, Any]:
        """Cancel a currently running background task."""
        cancelled = task_manager.cancel_task(task_id)
        return {
            "task_id": task_id,
            "cancelled": cancelled,
        }

    return mcp


def create_app(
    config: AppConfig | None = None,
    *,
    auth_token: str | None = None,
    backend: AgentBackend | None = None,
) -> Starlette:
    """Build the ASGI application with SecurityMiddleware wrapping FastMCP Streamable HTTP.

    TODO(security): When exposing this server across a shared LAN, terminate TLS 1.2+
    in front of this service using a reverse proxy (e.g., Caddy, Nginx, or Tailscale).
    """
    cfg = config or load_config()
    token = auth_token if auth_token is not None else load_auth_token()
    exec_backend = backend or build_backend(cfg.tasks.backend)
    task_manager = TaskManager(cfg, exec_backend)
    mcp_default = create_mcp_server(cfg, task_manager)
    mcp_personal = create_mcp_server(cfg, task_manager, fixed_profile="personal")
    mcp_gcp = create_mcp_server(cfg, task_manager, fixed_profile="gcp")

    app_default = mcp_default.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=True, host=cfg.server.host
    )
    app_personal = mcp_personal.streamable_http_app(
        streamable_http_path="/mcp/personal", stateless_http=True, host=cfg.server.host
    )
    app_gcp = mcp_gcp.streamable_http_app(
        streamable_http_path="/mcp/gcp", stateless_http=True, host=cfg.server.host
    )

    @asynccontextmanager
    async def combined_lifespan(parent_app: Starlette):
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(app_default.router.lifespan_context(app_default))
            await stack.enter_async_context(app_personal.router.lifespan_context(app_personal))
            await stack.enter_async_context(app_gcp.router.lifespan_context(app_gcp))
            yield

    app = Starlette(
        routes=[*app_default.routes, *app_personal.routes, *app_gcp.routes],
        lifespan=combined_lifespan,
        middleware=[
            Middleware(
                SecurityMiddleware,
                auth_token=token,
                allowed_origins=cfg.server.allowed_origins,
                rate_limit_per_minute=cfg.server.rate_limit_per_minute,
            )
        ],
    )
    return app


def main() -> None:
    cfg = load_config()
    app = create_app(cfg)
    logger.info(
        "Starting MCP Orchestrator on %s:%s (backend=%s, write_mode=%s)",
        cfg.server.host,
        cfg.server.port,
        cfg.tasks.backend,
        cfg.tasks.allow_write_mode,
    )
    uvicorn.run(app, host=cfg.server.host, port=cfg.server.port, log_level="info")


if __name__ == "__main__":
    main()
