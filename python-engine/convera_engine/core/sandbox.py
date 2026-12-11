"""Isolated per-job temporary working directory with guaranteed cleanup."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
from pathlib import Path
from types import TracebackType
from typing import Self

from convera_engine.core.errors import PermanentJobError

SAFE_JOB_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{8,64}$")


class JobSandbox:
    """Creates an isolated workspace `<base_dir>/<job_id>` and removes it on exit."""

    def __init__(self, base_dir: Path, job_id: str) -> None:
        if not SAFE_JOB_ID_RE.match(job_id):
            raise PermanentJobError("INVALID_JOB_ID", f"Unsafe job ID format: {job_id!r}")
        self.base_dir = base_dir.resolve()
        self.job_id = job_id
        self.root = (self.base_dir / job_id).resolve()
        self.inputs_dir = self.root / "inputs"
        self.outputs_dir = self.root / "outputs"
        self.scratch_dir = self.root / "scratch"

    def __enter__(self) -> Self:
        self.inputs_dir.mkdir(parents=True, exist_ok=True)
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        self.scratch_dir.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self.root, 0o700)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.cleanup()

    async def __aenter__(self) -> Self:
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.cleanup()

    def safe_input_path(self, filename: str) -> Path:
        """Resolve an input filename strictly inside `inputs_dir`."""
        return self._safe_resolve(self.inputs_dir, filename)

    def safe_output_path(self, filename: str) -> Path:
        """Resolve an output filename strictly inside `outputs_dir`."""
        return self._safe_resolve(self.outputs_dir, filename)

    def cleanup(self) -> None:
        """Force-delete the per-job temporary directory."""
        shutil.rmtree(self.root, ignore_errors=True)

    @staticmethod
    def _safe_resolve(parent: Path, filename: str) -> Path:
        base_name = Path(filename).name
        if not base_name or base_name in {".", ".."}:
            raise PermanentJobError("INVALID_FILENAME", "Invalid target filename.")
        candidate = (parent / base_name).resolve()
        if candidate.parent != parent.resolve():
            raise PermanentJobError("PATH_TRAVERSAL", "Resolved path escaped sandbox boundary.")
        return candidate
