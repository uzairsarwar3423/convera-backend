"""Lightweight stdlib async HTTP health & readiness server for Python workers."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from dataclasses import dataclass

import structlog

logger = structlog.get_logger(__name__)


@dataclass(slots=True)
class WorkerHealthServer:
    """Async TCP HTTP/1.1 health server exposing GET /health on HEALTH_PORT (default 8087)."""

    host: str
    port: int
    queue_name: str
    concurrency: int
    _started_at: float = 0.0
    _server: asyncio.AbstractServer | None = None

    async def start(self) -> int:
        if self.port <= 0:
            return 0
        self._started_at = time.monotonic()
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
        sockets = self._server.sockets or []
        bound_port = int(sockets[0].getsockname()[1]) if sockets else self.port
        logger.info("worker_health_server_started", host=self.host, port=bound_port)
        return bound_port

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=2.0)
            parts = request_line.decode("ascii", errors="ignore").strip().split()
            method = parts[0].upper() if len(parts) >= 1 else "GET"
            path = parts[1].split("?", 1)[0] if len(parts) >= 2 else "/"

            # Drain remaining request headers cleanly
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=1.0)
                if not line or line in (b"\r\n", b"\n"):
                    break

            if method in ("GET", "HEAD") and path in ("/", "/health", "/ready"):
                payload = json.dumps(
                    {
                        "success": True,
                        "data": {
                            "status": "ok",
                            "service": "convera-python-engine",
                            "queue": self.queue_name,
                            "concurrency": self.concurrency,
                            "uptimeSeconds": int(time.monotonic() - self._started_at),
                        },
                    }
                ).encode("utf-8")
                status_line = "HTTP/1.1 200 OK\r\n"
            else:
                payload = json.dumps({"success": False, "error": "Not Found"}).encode("utf-8")
                status_line = "HTTP/1.1 404 Not Found\r\n"

            headers = (
                f"{status_line}"
                "Content-Type: application/json\r\n"
                f"Content-Length: {len(payload)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            writer.write(headers)
            if method != "HEAD":
                writer.write(payload)
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
