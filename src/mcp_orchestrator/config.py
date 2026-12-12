"""Configuration loader and strict workspace path validation."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8000
    allowed_origins: tuple[str, ...] = ("http://localhost:3000", "http://127.0.0.1:3000")
    rate_limit_per_minute: int = 60


@dataclass(frozen=True)
class TaskConfig:
    backend: str = "agy"
    default_mode: str = "read_only"
    default_profile: str = "personal"
    allow_write_mode: bool = False
    max_concurrent_tasks: int = 4
    task_timeout_seconds: int = 1800
    max_task_timeout_seconds: int = 7200
    max_prompt_length: int = 16000
    max_result_preview_chars: int = 4000
    system_instructions_read_only: str = (
        "You are an expert code reviewer and software architect running in a clean, "
        "isolated session. Inspect the target workspace carefully and return a concise, "
        "structured summary of your findings."
    )
    system_instructions_write: str = (
        "You are an expert software engineer running in a clean, isolated session. "
        "Complete the requested task carefully and return a concise summary of changes "
        "and verification results."
    )


@dataclass(frozen=True)
class AppConfig:
    server: ServerConfig = field(default_factory=ServerConfig)
    tasks: TaskConfig = field(default_factory=TaskConfig)
    workspaces_root: Path = Path("/workspaces")
    data_dir: Path = Path("/data")

    def resolve_workspace(self, workspace_name: str | None) -> Path:
        """Resolve a workspace subdirectory strictly within workspaces_root.

        Prevents directory traversal (`../`) and prefix-matching bypasses
        (e.g., `/workspaces-evil` matching `/workspaces`).
        """
        root = self.workspaces_root.resolve()
        if not workspace_name or workspace_name.strip() in ("", "."):
            return root

        cleaned = workspace_name.strip()
        if "\x00" in cleaned or "\\" in cleaned:
            raise ValueError("Invalid workspace path.")

        candidate = (root / cleaned).resolve()
        root_str = str(root)
        cand_str = str(candidate)
        if cand_str != root_str and not cand_str.startswith(root_str + os.sep):
            raise ValueError("Workspace path escapes allowed root directory.")
        if not candidate.exists() or not candidate.is_dir():
            raise ValueError("Requested workspace directory does not exist.")
        return candidate

    def list_workspaces(self) -> list[str]:
        """List immediate subdirectories under workspaces_root."""
        root = self.workspaces_root.resolve()
        if not root.exists() or not root.is_dir():
            return []
        return sorted(
            entry.name
            for entry in root.iterdir()
            if entry.is_dir() and not entry.name.startswith(".")
        )


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data if isinstance(data, dict) else {}


def load_config(config_path: str | Path | None = None) -> AppConfig:
    """Load configuration from config.yaml with environment variable overrides."""
    path = Path(config_path or os.getenv("MCP_CONFIG_PATH", "config.yaml"))
    raw = _read_yaml(path)

    raw_server = raw.get("server", {}) if isinstance(raw.get("server"), dict) else {}
    raw_tasks = raw.get("tasks", {}) if isinstance(raw.get("tasks"), dict) else {}

    origins_env = os.getenv("MCP_ALLOWED_ORIGINS")
    if origins_env:
        allowed_origins = tuple(o.strip() for o in origins_env.split(",") if o.strip())
    else:
        raw_origins = raw_server.get("allowed_origins", ["http://localhost:3000", "http://127.0.0.1:3000"])
        allowed_origins = tuple(str(o) for o in raw_origins if str(o).strip())

    server_cfg = ServerConfig(
        host=os.getenv("MCP_HOST", str(raw_server.get("host", "127.0.0.1"))),
        port=int(os.getenv("MCP_PORT", str(raw_server.get("port", 8000)))),
        allowed_origins=allowed_origins,
        rate_limit_per_minute=int(
            os.getenv("MCP_RATE_LIMIT_PER_MINUTE", str(raw_server.get("rate_limit_per_minute", 60)))
        ),
    )

    allow_write_env = os.getenv("MCP_ALLOW_WRITE_MODE")
    if allow_write_env is not None:
        allow_write = allow_write_env.lower() in ("1", "true", "yes")
    else:
        allow_write = bool(raw_tasks.get("allow_write_mode", False))

    tasks_cfg = TaskConfig(
        backend=os.getenv("MCP_BACKEND", str(raw_tasks.get("backend", "agy"))),
        default_mode=os.getenv("MCP_DEFAULT_MODE", str(raw_tasks.get("default_mode", "read_only"))),
        default_profile=os.getenv("MCP_DEFAULT_PROFILE", str(raw_tasks.get("default_profile", "personal"))),
        allow_write_mode=allow_write,
        max_concurrent_tasks=int(raw_tasks.get("max_concurrent_tasks", 4)),
        task_timeout_seconds=int(
            os.getenv("MCP_TASK_TIMEOUT_SECONDS", str(raw_tasks.get("task_timeout_seconds", 1800)))
        ),
        max_task_timeout_seconds=int(raw_tasks.get("max_task_timeout_seconds", 7200)),
        max_prompt_length=int(raw_tasks.get("max_prompt_length", 16000)),
        max_result_preview_chars=int(raw_tasks.get("max_result_preview_chars", 4000)),
        system_instructions_read_only=str(
            raw_tasks.get("system_instructions_read_only", TaskConfig.system_instructions_read_only)
        ),
        system_instructions_write=str(
            raw_tasks.get("system_instructions_write", TaskConfig.system_instructions_write)
        ),
    )

    workspaces_root = Path(os.getenv("MCP_WORKSPACES_ROOT", str(raw.get("workspaces_root", "/workspaces"))))
    data_dir = Path(os.getenv("MCP_DATA_DIR", str(raw.get("data_dir", "/data"))))

    return AppConfig(
        server=server_cfg,
        tasks=tasks_cfg,
        workspaces_root=workspaces_root,
        data_dir=data_dir,
    )
