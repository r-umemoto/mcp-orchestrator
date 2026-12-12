"""Abstract interface for cloud/coding AI backends."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class BackendRequest:
    task_id: str
    title: str
    prompt: str
    workspace: Path
    mode: str  # "read_only" or "write"
    system_instructions: str
    profile: str = "personal"  # "personal" (Google Account) or "gcp" (Google Cloud Project)


@dataclass(frozen=True)
class BackendResult:
    output: str


class AgentBackend(ABC):
    """Base class for pluggable AI execution backends (Agy, future CLIs/SDKs)."""

    name: str = "base"

    @abstractmethod
    async def run(self, request: BackendRequest) -> BackendResult:
        """Execute a task inside a fresh, isolated session and return its output."""
