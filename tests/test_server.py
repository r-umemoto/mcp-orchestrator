"""Unit and security tests for MCP Orchestrator."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from mcp_orchestrator.backends.mock import MockBackend
from mcp_orchestrator.config import AppConfig, ServerConfig, TaskConfig
from mcp_orchestrator.security import load_auth_token
from mcp_orchestrator.server import create_app
from mcp_orchestrator.task_manager import TaskManager


@pytest.fixture()
def test_config(tmp_path: Path) -> AppConfig:
    workspaces = tmp_path / "workspaces"
    (workspaces / "repo-a").mkdir(parents=True)
    (workspaces / "repo-b").mkdir(parents=True)
    data_dir = tmp_path / "data"
    return AppConfig(
        server=ServerConfig(
            host="127.0.0.1",
            port=8000,
            allowed_origins=("http://localhost:3000",),
            rate_limit_per_minute=5,
        ),
        tasks=TaskConfig(
            backend="mock",
            default_mode="read_only",
            allow_write_mode=False,
            max_concurrent_tasks=2,
            task_timeout_seconds=10,
        ),
        workspaces_root=workspaces,
        data_dir=data_dir,
    )


def test_auth_token_fails_closed_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_AUTH_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        load_auth_token()

    monkeypatch.setenv("MCP_AUTH_TOKEN", "short")
    with pytest.raises(RuntimeError):
        load_auth_token()


def test_workspace_path_traversal_blocked(test_config: AppConfig, tmp_path: Path) -> None:
    # Sibling directory with matching prefix should be rejected
    evil_sibling = tmp_path / "workspaces-evil"
    evil_sibling.mkdir()

    assert test_config.resolve_workspace("repo-a") == (test_config.workspaces_root / "repo-a").resolve()
    assert test_config.list_workspaces() == ["repo-a", "repo-b"]

    with pytest.raises(ValueError):
        test_config.resolve_workspace("../workspaces-evil")

    with pytest.raises(ValueError):
        test_config.resolve_workspace("..\\workspaces-evil")

    with pytest.raises(ValueError):
        test_config.resolve_workspace("/etc")


async def test_async_task_lifecycle_and_write_policy(test_config: AppConfig) -> None:
    manager = TaskManager(test_config, MockBackend(delay_seconds=0.05))

    # Write mode must be rejected when allow_write_mode is False
    with pytest.raises(ValueError, match="write mode is disabled"):
        await manager.start_task(title="Edit code", prompt="Change main.py", mode="write")

    record = await manager.start_task(
        title="Review PR #42",
        prompt="Inspect auth middleware changes in repo-a.",
        workspace="repo-a",
        mode="read_only",
    )
    assert record.task_id.startswith("task_")
    assert record.status == "queued"

    # Wait for background completion
    for _ in range(30):
        current = manager.get_task(record.task_id)
        if current and current.status == "completed":
            break
        await asyncio.sleep(0.02)

    final = manager.get_task(record.task_id)
    assert final is not None
    assert final.status == "completed"
    assert final.result is not None
    assert "Review PR #42" in final.result

    listed = manager.list_tasks(status="completed")
    assert any(t.task_id == record.task_id for t in listed)


async def test_http_security_headers_auth_and_rate_limit(test_config: AppConfig) -> None:
    token = "test-secret-token-0123456789abcdef"
    app = create_app(test_config, auth_token=token, backend=MockBackend(delay_seconds=0.01))

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # 1. Health endpoint works without auth and includes security headers
        health = await client.get("/healthz")
        assert health.status_code == 200
        assert health.headers["x-content-type-options"] == "nosniff"
        assert health.headers["x-frame-options"] == "DENY"

        # 2. Disallowed HTTP method rejected
        bad_method = await client.request("TRACE", "/mcp")
        assert bad_method.status_code == 405

        # 3. Missing / invalid Bearer token fails closed (401)
        unauth = await client.post("/mcp", json={})
        assert unauth.status_code == 401

        wrong_auth = await client.post(
            "/mcp",
            headers={"Authorization": "Bearer wrong-token-0123456789"},
            json={},
        )
        assert wrong_auth.status_code == 401

        # 4. Rate limit kicks in after configured limit (5 requests/min)
        statuses = []
        for _ in range(5):
            r = await client.post("/mcp", json={})
            statuses.append(r.status_code)
        assert 429 in statuses
