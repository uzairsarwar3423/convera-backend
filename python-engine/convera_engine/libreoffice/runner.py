"""Isolated LibreOffice headless runner preventing `.lock` collisions under concurrency."""

from __future__ import annotations

import asyncio
import shutil
import uuid
from pathlib import Path

from convera_engine.core.errors import PermanentJobError, TransientJobError


class LibreOfficeRunner:
    """Executes headless LibreOffice conversions using unique per-invocation profiles.

    Using an explicit `-env:UserInstallation` directory per job guarantees zero
    `.lock` contention or 0-byte PDF corruption when multiple conversions run concurrently.
    """

    def __init__(self, binary_name: str = "libreoffice", timeout_seconds: int = 120) -> None:
        self.binary_name = binary_name
        self.timeout_seconds = timeout_seconds

    async def convert(
        self,
        input_path: Path,
        output_dir: Path,
        target_format: str,
        *,
        profile_base_dir: Path | None = None,
    ) -> Path:
        executable = shutil.which(self.binary_name) or shutil.which("soffice")
        if not executable:
            raise TransientJobError(
                "LIBREOFFICE_UNAVAILABLE",
                f"LibreOffice binary ({self.binary_name}/soffice) not found in PATH.",
            )

        output_dir.mkdir(parents=True, exist_ok=True)
        profile_root = (profile_base_dir or output_dir.parent) / f"lo-profile-{uuid.uuid4().hex}"
        profile_root.mkdir(parents=True, exist_ok=True)

        cmd = [
            executable,
            "--headless",
            "--nologo",
            "--nodefault",
            "--nolockcheck",
            "--norestore",
            "--nofirststartwizard",
            f"-env:UserInstallation={profile_root.resolve().as_uri()}",
            "--convert-to",
            target_format,
            "--outdir",
            str(output_dir.resolve()),
            str(input_path.resolve()),
        ]

        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=self.timeout_seconds
            )
        except TimeoutError as exc:
            if proc is not None and proc.returncode is None:
                proc.kill()
                await proc.wait()
            raise PermanentJobError(
                "PROCESSING_TIMEOUT",
                f"LibreOffice conversion timed out after {self.timeout_seconds}s.",
            ) from exc
        finally:
            shutil.rmtree(profile_root, ignore_errors=True)

        if proc.returncode != 0:
            err_msg = stderr.decode("utf-8", errors="replace") or stdout.decode(
                "utf-8", errors="replace"
            )
            raise PermanentJobError(
                "CONVERSION_FAILED",
                f"LibreOffice exited with code {proc.returncode}: {err_msg.strip()[:300]}",
            )

        ext = target_format.split(":")[0].lstrip(".")
        expected = output_dir / f"{input_path.stem}.{ext}"
        if not expected.is_file() or expected.stat().st_size == 0:
            raise PermanentJobError(
                "CONVERSION_FAILED",
                f"LibreOffice did not produce expected output file {expected.name}.",
            )
        return expected
