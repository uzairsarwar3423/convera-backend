"""Tests for BullMQ job execution lifecycle, stage events, cancellation, and cleanup."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from bullmq.custom_errors import UnrecoverableError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from convera_engine.config import EngineConfig
from convera_engine.core.health import WorkerHealthServer
from convera_engine.core.registry import ConverterContext, ConverterRegistry, ConverterResult
from convera_engine.core.worker import process_conversion_job


class MemoryEvents:
    def __init__(self, cancelled_ids: set[str] | None = None) -> None:
        self.events: list[tuple[str, str | None, dict[str, Any] | None]] = []
        self.cancelled_ids = cancelled_ids or set()

    async def publish_stage(
        self,
        job_id: str,
        device_id: str,
        stage: str,
        message: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        self.events.append((stage, message, extra))

    async def is_cancelled(self, job_id: str) -> bool:
        return job_id in self.cancelled_ids

    async def close(self) -> None:
        return None


class LocalTestStorage:
    def __init__(self, fixture_bytes: bytes) -> None:
        self.fixture_bytes = fixture_bytes
        self.uploaded: list[tuple[Path, str]] = []

    async def download_to_path(self, signed_url: str, destination: Path) -> Path:
        destination.write_bytes(self.fixture_bytes)
        return destination

    async def upload_private_raw(self, source_path: Path, public_id: str) -> dict[str, object]:
        self.uploaded.append((source_path, public_id))
        return {
            "publicId": public_id,
            "bytes": source_path.stat().st_size,
            "resourceType": "raw",
            "deliveryType": "authenticated",
        }


def _make_pdf_bytes() -> bytes:
    import io

    buf = io.BytesIO()
    with pikepdf.Pdf.new() as pdf:
        pdf.add_blank_page(page_size=(595, 842))
        pdf.save(buf)
    return buf.getvalue()


def _make_config(tmp_path: Path, hex_key: str) -> EngineConfig:
    return EngineConfig(
        env="test",
        redis_url="redis://localhost:6379",
        cloudinary_cloud_name="test",
        cloudinary_api_key="key",
        cloudinary_api_secret="sec",
        cloudinary_root_folder="convera/test",
        job_payload_encryption_key=hex_key,
        worker_queue_name="convert-fast",
        worker_concurrency=2,
        unoserver_host="127.0.0.1",
        unoserver_port=2003,
        temp_work_dir=tmp_path,
        max_job_timeout_seconds=2,
        max_pdf_pages=200,
        max_ocr_pages=30,
        max_ooxml_uncompressed_bytes=250 * 1024 * 1024,
        max_zip_compression_ratio=100.0,
    )


async def test_process_conversion_job_runs_full_lifecycle_and_cleans_sandbox(
    tmp_path: Path,
) -> None:
    key = os.urandom(32)
    iv = os.urandom(12)
    combined = AESGCM(key).encrypt(iv, b"myPass123", None)
    encrypted_pw = f"{iv.hex()}:{combined[-16:].hex()}:{combined[:-16].hex()}"

    captured_secret: list[str] = []

    async def dummy_copy_pdf(ctx: ConverterContext) -> ConverterResult:
        captured_secret.append(ctx.secrets["userPassword"])
        await ctx.emit_stage("converting", "Processing PDF...")
        out = ctx.sandbox.safe_output_path("out.pdf")
        out.write_bytes(ctx.inputs[0].local_path.read_bytes())  # type: ignore[union-attr]
        return ConverterResult(
            output_path=out,
            output_filename="result.pdf",
            output_extension=".pdf",
            output_mime_type="application/pdf",
        )

    registry = ConverterRegistry()
    registry.register("protect-pdf", dummy_copy_pdf)
    events = MemoryEvents()
    storage = LocalTestStorage(_make_pdf_bytes())

    result = await process_conversion_job(
        {
            "jobId": "job-11112222",
            "deviceId": "dev-11112222",
            "toolId": "protect-pdf",
            "inputs": [
                {
                    "fileId": "file-1",
                    "filename": "doc.pdf",
                    "extension": ".pdf",
                    "signedUrl": "https://example.invalid/doc.pdf",
                }
            ],
            "encryptedSecrets": {"userPassword": encrypted_pw},
        },
        config=_make_config(tmp_path, key.hex()),
        registry=registry,
        storage=storage,
        events=events,
    )

    assert captured_secret == ["myPass123"]
    stages = [s for s, _, _ in events.events]
    assert stages == [
        "preparing",
        "processing",
        "converting",
        "finalizing",
        "uploading_result",
        "completed",
    ]
    assert result["outputFilename"] == "result.pdf"
    assert not (tmp_path / "job-11112222").exists()


async def test_process_conversion_job_respects_cancellation_and_timeout(tmp_path: Path) -> None:
    key_hex = os.urandom(32).hex()
    registry = ConverterRegistry()

    async def slow_handler(ctx: ConverterContext) -> ConverterResult:
        await asyncio.sleep(5)
        raise AssertionError("Should have timed out")

    registry.register("compress-pdf", slow_handler)
    sample_inputs = [
        {"fileId": "f1", "filename": "a.pdf", "extension": ".pdf", "signedUrl": "x"}
    ]

    # 1. Cancelled before processing
    cancel_events = MemoryEvents(cancelled_ids={"job-cancel01"})
    with pytest.raises(UnrecoverableError):
        await process_conversion_job(
            {
                "jobId": "job-cancel01",
                "deviceId": "dev-1",
                "toolId": "compress-pdf",
                "inputs": sample_inputs,
            },
            config=_make_config(tmp_path, key_hex),
            registry=registry,
            storage=LocalTestStorage(_make_pdf_bytes()),
            events=cancel_events,
        )
    assert cancel_events.events[-1][0] == "cancelled"

    # 2. Timeout enforcement + sandbox cleanup
    timeout_events = MemoryEvents()
    with pytest.raises(UnrecoverableError):
        await process_conversion_job(
            {
                "jobId": "job-timeout1",
                "deviceId": "dev-1",
                "toolId": "compress-pdf",
                "inputs": sample_inputs,
            },
            config=_make_config(tmp_path, key_hex),
            registry=registry,
            storage=LocalTestStorage(_make_pdf_bytes()),
            events=timeout_events,
        )
    assert timeout_events.events[-1][0] == "failed"
    assert timeout_events.events[-1][2]["errorCode"] == "PROCESSING_TIMEOUT"
    assert not (tmp_path / "job-timeout1").exists()


async def test_worker_health_server_responds_ok() -> None:
    import httpx

    server = WorkerHealthServer(
        host="127.0.0.1",
        port=0,
        queue_name="convert-fast",
        concurrency=4,
    )
    server.port = 0
    # Start directly on ephemeral port for isolated unit verification
    server._server = await asyncio.start_server(server._handle_client, "127.0.0.1", 0)
    bound_port = int(server._server.sockets[0].getsockname()[1])
    try:
        async with httpx.AsyncClient() as client:
            res = await client.get(f"http://127.0.0.1:{bound_port}/health")
            assert res.status_code == 200
            body = res.json()
            assert body["success"] is True
            assert body["data"]["service"] == "convera-python-engine"
            assert body["data"]["queue"] == "convert-fast"

            miss = await client.get(f"http://127.0.0.1:{bound_port}/unknown")
            assert miss.status_code == 404
    finally:
        await server.close()
