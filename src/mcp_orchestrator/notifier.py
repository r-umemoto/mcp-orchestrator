"""Completion notifier supporting self-hosted ntfy and generic JSON webhooks."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)

ALLOWED_SCHEMES = frozenset({"http", "https"})


class TaskNotifier:
    """Sends best-effort push notifications when background tasks finish."""

    def __init__(
        self,
        url: str | None = None,
        *,
        fmt: str | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        raw_url = (url if url is not None else os.getenv("MCP_NOTIFY_URL", "")).strip()
        self._fmt = (fmt if fmt is not None else os.getenv("MCP_NOTIFY_FORMAT", "ntfy")).strip().lower()
        self._timeout = timeout_seconds
        self._url = self._validate_url(raw_url)

    @staticmethod
    def _validate_url(raw_url: str) -> str:
        if not raw_url:
            return ""
        parsed = urllib.parse.urlparse(raw_url)
        if parsed.scheme not in ALLOWED_SCHEMES or not parsed.netloc:
            logger.warning("Ignoring invalid MCP_NOTIFY_URL (must be http/https).")
            return ""
        return raw_url

    @property
    def enabled(self) -> bool:
        return bool(self._url)

    def _send_sync(
        self,
        *,
        task_id: str,
        title: str,
        workspace: str,
        status: str,
        summary: str,
    ) -> None:
        if not self._url:
            return

        short_summary = summary.strip()
        if len(short_summary) > 400:
            short_summary = short_summary[:400] + "..."

        body_text = (
            f"Task: {title} ({task_id})\n"
            f"Workspace: {workspace}\n"
            f"Status: {status}\n\n"
            f"{short_summary}"
        )

        if self._fmt == "json":
            payload = json.dumps({"text": body_text, "content": body_text}).encode("utf-8")
            headers = {"Content-Type": "application/json; charset=utf-8"}
        else:
            # ntfy native HTTP publish
            tag = "white_check_mark" if status == "completed" else ("x" if status == "failed" else "no_entry_sign")
            priority = "high" if status == "failed" else "default"
            safe_title = f"[{status.upper()}] {title}".encode("ascii", errors="ignore").decode("ascii").strip()
            if not safe_title:
                safe_title = f"[{status.upper()}] {task_id}"
            payload = body_text.encode("utf-8")
            headers = {
                "Content-Type": "text/plain; charset=utf-8",
                "Title": safe_title[:120],
                "Priority": priority,
                "Tags": tag,
            }

        req = urllib.request.Request(self._url, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                if resp.status >= 400:
                    logger.warning("Notification endpoint returned HTTP %s", resp.status)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            logger.warning("Failed to send task completion notification: %s", exc)

    async def notify(
        self,
        *,
        task_id: str,
        title: str,
        workspace: str,
        status: str,
        summary: str,
    ) -> None:
        if not self._url:
            return
        await asyncio.to_thread(
            self._send_sync,
            task_id=task_id,
            title=title,
            workspace=workspace,
            status=status,
            summary=summary,
        )
