"""Async task manager with SQLite persistence (parameterized queries only)."""

from __future__ import annotations

import asyncio
import logging
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from mcp_orchestrator.backends.base import AgentBackend, BackendRequest
from mcp_orchestrator.config import AppConfig
from mcp_orchestrator.notifier import TaskNotifier

logger = logging.getLogger(__name__)

VALID_STATUSES = frozenset({"queued", "running", "completed", "failed", "cancelled"})
VALID_PROFILES = frozenset({"personal", "gcp", "default"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class TaskRecord:
    task_id: str
    title: str
    workspace: str
    mode: str
    backend: str
    status: str
    created_at: str
    updated_at: str
    result: str | None = None
    error: str | None = None


class TaskManager:
    """Dispatches and tracks isolated async agent tasks with SQLite persistence."""

    def __init__(
        self,
        config: AppConfig,
        backend: AgentBackend,
        notifier: TaskNotifier | None = None,
    ) -> None:
        self._config = config
        self._backend = backend
        self._notifier = notifier if notifier is not None else TaskNotifier()
        self._semaphore = asyncio.Semaphore(max(1, config.tasks.max_concurrent_tasks))
        self._running_handles: dict[str, asyncio.Task] = {}

        config.data_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = config.data_dir / "tasks.db"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    workspace TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    backend TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    result TEXT,
                    error TEXT
                )
                """
            )
            conn.commit()

    def _row_to_record(self, row: sqlite3.Row) -> TaskRecord:
        return TaskRecord(
            task_id=row["task_id"],
            title=row["title"],
            workspace=row["workspace"],
            mode=row["mode"],
            backend=row["backend"],
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            result=row["result"],
            error=row["error"],
        )

    def _update_task(
        self,
        task_id: str,
        *,
        status: str,
        result: str | None = None,
        error: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE tasks
                SET status = ?, updated_at = ?, result = ?, error = ?
                WHERE task_id = ?
                """,
                (status, _utc_now(), result, error, task_id),
            )
            conn.commit()

    async def start_task(
        self,
        *,
        title: str,
        prompt: str,
        workspace: str | None = None,
        mode: str | None = None,
        timeout_seconds: int | None = None,
        profile: str | None = None,
    ) -> TaskRecord:
        clean_title = title.strip()
        clean_prompt = prompt.strip()
        if not clean_title or len(clean_title) > 200:
            raise ValueError("title must be between 1 and 200 characters.")
        if not clean_prompt or len(clean_prompt) > self._config.tasks.max_prompt_length:
            raise ValueError(
                f"prompt must be between 1 and {self._config.tasks.max_prompt_length} characters."
            )

        selected_mode = (mode or self._config.tasks.default_mode).strip().lower()
        if selected_mode not in ("read_only", "write"):
            raise ValueError("mode must be 'read_only' or 'write'.")
        if selected_mode == "write" and not self._config.tasks.allow_write_mode:
            raise ValueError(
                "write mode is disabled by server policy. "
                "Enable tasks.allow_write_mode in config.yaml to permit write sessions."
            )

        selected_profile = (profile or self._config.tasks.default_profile).strip().lower()
        if selected_profile not in VALID_PROFILES:
            raise ValueError(f"profile must be one of {sorted(VALID_PROFILES)}.")

        resolved_timeout = self._config.tasks.task_timeout_seconds
        if timeout_seconds is not None and timeout_seconds > 0:
            max_t = self._config.tasks.max_task_timeout_seconds
            if timeout_seconds < 30 or timeout_seconds > max_t:
                raise ValueError(f"timeout_seconds must be between 30 and {max_t}.")
            resolved_timeout = timeout_seconds

        resolved_workspace: Path = self._config.resolve_workspace(workspace)
        task_id = f"task_{secrets.token_hex(6)}"
        now = _utc_now()

        record = TaskRecord(
            task_id=task_id,
            title=clean_title,
            workspace=str(resolved_workspace),
            mode=selected_mode,
            backend=self._backend.name,
            status="queued",
            created_at=now,
            updated_at=now,
        )

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tasks (
                    task_id, title, workspace, mode, backend, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.task_id,
                    record.title,
                    record.workspace,
                    record.mode,
                    record.backend,
                    record.status,
                    record.created_at,
                    record.updated_at,
                ),
            )
            conn.commit()

        system_instructions = (
            self._config.tasks.system_instructions_write
            if selected_mode == "write"
            else self._config.tasks.system_instructions_read_only
        )
        backend_req = BackendRequest(
            task_id=task_id,
            title=clean_title,
            prompt=clean_prompt,
            workspace=resolved_workspace,
            mode=selected_mode,
            system_instructions=system_instructions,
            profile=selected_profile,
        )

        handle = asyncio.create_task(
            self._execute_task(backend_req, timeout_seconds=resolved_timeout),
            name=task_id,
        )
        self._running_handles[task_id] = handle
        handle.add_done_callback(lambda _: self._running_handles.pop(task_id, None))
        return record

    async def _execute_task(self, request: BackendRequest, *, timeout_seconds: int) -> None:
        final_status = "failed"
        final_summary = ""
        try:
            async with self._semaphore:
                self._update_task(request.task_id, status="running")
                res = await asyncio.wait_for(
                    self._backend.run(request),
                    timeout=timeout_seconds,
                )
                self._update_task(request.task_id, status="completed", result=res.output)
                final_status = "completed"
                final_summary = res.output
        except asyncio.CancelledError:
            final_status = "cancelled"
            final_summary = "Task was cancelled."
            self._update_task(request.task_id, status=final_status, error=final_summary)
            await self._notifier.notify(
                task_id=request.task_id,
                title=request.title,
                workspace=str(request.workspace),
                status=final_status,
                summary=final_summary,
            )
            raise
        except TimeoutError:
            logger.warning("Task %s timed out after %ss", request.task_id, timeout_seconds)
            final_status = "failed"
            final_summary = f"Task exceeded the execution timeout ({timeout_seconds}s)."
            self._update_task(request.task_id, status=final_status, error=final_summary)
        except Exception:
            logger.exception("Task %s failed during execution", request.task_id)
            final_status = "failed"
            final_summary = "Task execution failed. Check server logs for details."
            self._update_task(request.task_id, status=final_status, error=final_summary)

        await self._notifier.notify(
            task_id=request.task_id,
            title=request.title,
            workspace=str(request.workspace),
            status=final_status,
            summary=final_summary,
        )

    def list_tasks(self, *, status: str | None = None, limit: int = 20) -> list[TaskRecord]:
        bounded_limit = max(1, min(limit, 100))
        clean_status = status.strip().lower() if status else ""
        if clean_status and clean_status not in VALID_STATUSES:
            raise ValueError(f"Invalid status filter. Allowed: {sorted(VALID_STATUSES)}")

        with self._connect() as conn:
            if clean_status:
                rows = conn.execute(
                    """
                    SELECT * FROM tasks
                    WHERE status = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (clean_status, bounded_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM tasks
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (bounded_limit,),
                ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def get_task(self, task_id: str) -> TaskRecord | None:
        clean_id = task_id.strip()
        if not clean_id or len(clean_id) > 64:
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (clean_id,),
            ).fetchone()
        return self._row_to_record(row) if row else None

    def cancel_task(self, task_id: str) -> bool:
        handle = self._running_handles.get(task_id.strip())
        if handle and not handle.done():
            handle.cancel()
            return True
        return False
