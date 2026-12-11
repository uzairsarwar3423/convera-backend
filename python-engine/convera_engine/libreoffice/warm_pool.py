"""Warm persistent LibreOffice (`unoserver`) manager with clean isolated subprocess fallback."""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import shutil
import socket
from pathlib import Path

import structlog

logger = structlog.get_logger(__name__)


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class WarmLibreOfficePool:
    """Manages one warm persistent `unoserver` process per worker for low-latency PDF exports."""

    def __init__(self) -> None:
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None
        self._proc_loop: asyncio.AbstractEventLoop | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._port: int | None = None
        self._uno_port: int | None = None
        self._profile_dir: Path | None = None
        self._disabled = False

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    def is_supported(self) -> bool:
        if self._disabled:
            return False
        return bool(shutil.which("unoserver") and shutil.which("unoconvert"))

    async def _is_port_listening(self, port: int) -> bool:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", port), timeout=0.6
            )
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            del reader
            return True
        except Exception:
            return False

    async def ensure_started(self) -> int:
        if (
            self._proc is not None
            and self._proc.returncode is None
            and self._port is not None
            and await self._is_port_listening(self._port)
        ):
            return self._port

        await self.shutdown()
        unoserver_bin = shutil.which("unoserver")
        if not unoserver_bin:
            raise RuntimeError("unoserver binary not found in PATH")

        port = _pick_free_port()
        uno_port = _pick_free_port()
        self._port = port
        self._uno_port = uno_port

        self._proc_loop = asyncio.get_running_loop()
        self._proc = await asyncio.create_subprocess_exec(
            unoserver_bin,
            "--interface",
            "127.0.0.1",
            "--port",
            str(port),
            "--uno-port",
            str(uno_port),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )

        # Wait up to 8s for LibreOffice UNO listener socket to accept connections
        for _ in range(40):
            if self._proc.returncode is not None:
                err = ""
                if self._proc.stderr:
                    err = (await self._proc.stderr.read()).decode("utf-8", errors="replace")[:250]
                raise RuntimeError(f"unoserver exited during startup: {err}")
            if await self._is_port_listening(port):
                logger.info("warm_unoserver_ready", port=port, uno_port=uno_port)
                return port
            await asyncio.sleep(0.2)

        await self.shutdown()
        raise RuntimeError("Timed out waiting for warm unoserver listener")

    async def convert_to_pdf(
        self,
        input_path: Path,
        output_path: Path,
        *,
        timeout_seconds: int = 90,
        output_filter: str | None = None,
        filter_options: list[str] | None = None,
    ) -> bool:
        """Convert via warm unoserver when available; returns False if fallback should run."""
        if not self.is_supported():
            return False

        unoconvert_bin = shutil.which("unoconvert")
        if not unoconvert_bin:
            return False

        async with self._get_lock():
            try:
                port = await self.ensure_started()
            except Exception as exc:
                logger.warning("warm_unoserver_unavailable", reason=str(exc))
                return False

            cmd = [
                unoconvert_bin,
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--convert-to",
                "pdf",
            ]
            if output_filter:
                cmd.extend(["--output-filter", output_filter])
            for opt in (
                "ExportBookmarks=true",
                "UseTaggedPDF=true",
                "Quality=92",
                "MaxImageResolution=300",
                *(filter_options or ()),
            ):
                cmd.extend(["--filter-option", opt])
            cmd.extend([str(input_path.resolve()), str(output_path.resolve())])

            proc: asyncio.subprocess.Process | None = None
            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, stderr = await asyncio.wait_for(
                    proc.communicate(), timeout=timeout_seconds
                )
            except TimeoutError:
                if proc is not None and proc.returncode is None:
                    proc.kill()
                    await proc.wait()
                await self.shutdown()
                return False

            if proc.returncode != 0 or not output_path.is_file() or output_path.stat().st_size == 0:
                err = stderr.decode("utf-8", errors="replace").strip()[:240]
                logger.warning("warm_unoconvert_fallback", returncode=proc.returncode, stderr=err)
                # Restart warm daemon in case UNO connection wedged
                await self.shutdown()
                return False

            return True

    async def shutdown(self) -> None:
        if self._proc is not None:
            current_loop = asyncio.get_running_loop()
            same_loop = self._proc_loop is current_loop and not current_loop.is_closed()
            if self._proc.returncode is None:
                with contextlib.suppress(ProcessLookupError, RuntimeError):
                    self._proc.terminate()
                if same_loop:
                    try:
                        await asyncio.wait_for(self._proc.wait(), timeout=3.0)
                    except (TimeoutError, RuntimeError):
                        with contextlib.suppress(ProcessLookupError, RuntimeError):
                            self._proc.kill()
                        with contextlib.suppress(TimeoutError, RuntimeError):
                            await asyncio.wait_for(self._proc.wait(), timeout=1.0)
                else:
                    with contextlib.suppress(ProcessLookupError, RuntimeError):
                        self._proc.kill()
            self._proc = None
            self._proc_loop = None
        if self._profile_dir is not None:
            shutil.rmtree(self._profile_dir, ignore_errors=True)
            self._profile_dir = None


_DEFAULT_WARM_POOL = WarmLibreOfficePool()


def get_warm_libreoffice_pool() -> WarmLibreOfficePool:
    return _DEFAULT_WARM_POOL


def _sync_cleanup() -> None:
    proc = _DEFAULT_WARM_POOL._proc
    if proc is not None and proc.returncode is None:
        with contextlib.suppress(Exception):
            proc.kill()


atexit.register(_sync_cleanup)
