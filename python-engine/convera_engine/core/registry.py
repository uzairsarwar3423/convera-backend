"""Converter registry and execution context contracts."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from convera_engine.core.errors import PermanentJobError
from convera_engine.core.sandbox import JobSandbox


@dataclass(slots=True)
class InputAssetSpec:
    """Validated input file metadata delivered inside a BullMQ job payload."""

    file_id: str
    filename: str
    extension: str
    signed_url: str
    local_path: Path | None = None
    page_count: int | None = None


@dataclass(slots=True)
class ConverterContext:
    """Runtime execution context passed into each tool converter."""

    job_id: str
    device_id: str
    tool_id: str
    sandbox: JobSandbox
    inputs: list[InputAssetSpec]
    options: dict[str, Any]
    secrets: dict[str, str]
    emit_stage: Callable[..., Awaitable[None]]
    check_cancelled: Callable[[], Awaitable[None]]

    async def emit_progress(
        self,
        stage: str,
        message: str | None = None,
        progress: int | None = None,
    ) -> None:
        """Emit stage message with optional 1..99 progress safely for both 2-arg and 3-arg hooks."""
        if progress is None:
            await self.emit_stage(stage, message)
            return
        try:
            await self.emit_stage(stage, message, progress)
        except TypeError:
            await self.emit_stage(stage, message)


@dataclass(slots=True)
class ConverterResult:
    """Structured result returned by a tool converter."""

    output_path: Path
    output_filename: str
    output_extension: str
    output_mime_type: str
    allow_encrypted_pdf: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


ConverterHandler = Callable[[ConverterContext], Awaitable[ConverterResult]]


class ConverterRegistry:
    """Maps canonical `tool_id` strings to async converter handlers."""

    def __init__(self) -> None:
        self._handlers: dict[str, ConverterHandler] = {}

    def register(self, tool_id: str, handler: ConverterHandler) -> None:
        self._handlers[tool_id] = handler

    def get(self, tool_id: str) -> ConverterHandler:
        handler = self._handlers.get(tool_id)
        if handler is None:
            raise PermanentJobError(
                "UNSUPPORTED_TOOL",
                f"No converter handler is registered for tool '{tool_id}'.",
            )
        return handler

    def list_registered_tools(self) -> list[str]:
        return sorted(self._handlers.keys())
