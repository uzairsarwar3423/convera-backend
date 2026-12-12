"""Official BullMQ Python worker runner and job execution lifecycle."""

from __future__ import annotations

import asyncio
import contextlib
import signal
import time
import uuid
from typing import Any

with contextlib.suppress(ImportError):
    import resource

import structlog
from bullmq import Worker
from bullmq.custom_errors import UnrecoverableError

from convera_engine.config import EngineConfig
from convera_engine.converters.ocr_helper import warmup_ocr_engine
from convera_engine.core.crypto import decrypt_aes_gcm, redact_sensitive, sha256_file
from convera_engine.core.errors import EngineError, PermanentJobError
from convera_engine.core.events import EventPublisher, RedisEventPublisher
from convera_engine.core.health import WorkerHealthServer
from convera_engine.core.preview_renderer import (
    prewarm_local_preview_cache,
    run_preview_render_job,
)
from convera_engine.core.registry import ConverterContext, ConverterRegistry, InputAssetSpec
from convera_engine.core.sandbox import JobSandbox
from convera_engine.libreoffice.warm_pool import get_warm_libreoffice_pool
from convera_engine.security.validators import validate_input_file, validate_output_file
from convera_engine.storage.cloudinary_client import CloudinaryStorageClient, StorageClient

logger = structlog.get_logger(__name__)


async def process_conversion_job(
    job_data: dict[str, Any],
    *,
    config: EngineConfig,
    registry: ConverterRegistry,
    storage: StorageClient,
    events: EventPublisher,
    is_final_attempt: bool = True,
) -> dict[str, Any]:
    """Execute one conversion or preview job inside an isolated sandbox with full validation."""
    if job_data.get("kind") == "preview_render":
        return await run_preview_render_job(
            job_data, config=config, storage=storage, events=events
        )

    started = time.monotonic()
    job_id = str(job_data.get("jobId", ""))
    device_id = str(job_data.get("deviceId", ""))
    tool_id = str(job_data.get("toolId", ""))
    raw_inputs = job_data.get("inputs") or []
    options = dict(job_data.get("options") or {})
    encrypted_secrets = job_data.get("encryptedSecrets") or {}

    if (
        not job_id
        or not device_id
        or not tool_id
        or not isinstance(raw_inputs, list)
        or not raw_inputs
    ):
        raise UnrecoverableError(
            "Malformed job payload: missing jobId, deviceId, toolId, or inputs."
        )

    async def emit_stage(
        self_stage: str, message: str | None = None, progress: int | None = None
    ) -> None:
        extra = (
            {"progress": max(1, min(99, int(progress)))}
            if progress is not None
            else None
        )
        await events.publish_stage(job_id, device_id, self_stage, message, extra=extra)

    async def check_cancelled() -> None:
        if await events.is_cancelled(job_id):
            raise PermanentJobError("JOB_CANCELLED", "Conversion job was cancelled by the user.")

    try:
        await check_cancelled()
        handler = registry.get(tool_id)

        secrets: dict[str, str] = {}
        if isinstance(encrypted_secrets, dict):
            for key, cipher_payload in encrypted_secrets.items():
                if isinstance(cipher_payload, str) and cipher_payload:
                    secrets[str(key)] = decrypt_aes_gcm(
                        cipher_payload, config.job_payload_encryption_key
                    )

        async with JobSandbox(config.temp_work_dir, job_id) as sandbox:
            await emit_stage("preparing", "Checking document...", 10)

            dl_sem = asyncio.Semaphore(6)

            async def _fetch_and_validate(idx: int, item: dict[str, Any]) -> InputAssetSpec:
                async with dl_sem:
                    await check_cancelled()
                    file_id = str(item["fileId"])
                    filename = str(item["filename"])
                    ext = str(item["extension"]).lower()
                    signed_url = str(item["signedUrl"])

                    local_name = f"{idx:02d}_{file_id}{ext}"
                    local_path = sandbox.safe_input_path(local_name)
                    await storage.download_to_path(signed_url, local_path)

                    page_count = await asyncio.to_thread(
                        validate_input_file,
                        local_path,
                        ext,
                        max_pages=config.max_pdf_pages,
                        max_ooxml_bytes=config.max_ooxml_uncompressed_bytes,
                        max_zip_ratio=config.max_zip_compression_ratio,
                    )
                    return InputAssetSpec(
                        file_id=file_id,
                        filename=filename,
                        extension=ext,
                        signed_url=signed_url,
                        local_path=local_path,
                        page_count=page_count,
                    )

            if len(raw_inputs) == 1:
                parsed_inputs = [await _fetch_and_validate(0, raw_inputs[0])]
            else:
                parsed_inputs = list(
                    await asyncio.gather(
                        *[_fetch_and_validate(i, item) for i, item in enumerate(raw_inputs)]
                    )
                )

            await check_cancelled()
            await emit_stage("processing", "Starting conversion...", 19)

            ctx = ConverterContext(
                job_id=job_id,
                device_id=device_id,
                tool_id=tool_id,
                sandbox=sandbox,
                inputs=parsed_inputs,
                options=options,
                secrets=secrets,
                emit_stage=emit_stage,
                check_cancelled=check_cancelled,
            )

            try:
                result = await asyncio.wait_for(
                    handler(ctx), timeout=config.max_job_timeout_seconds
                )
            except TimeoutError as exc:
                raise PermanentJobError(
                    "PROCESSING_TIMEOUT",
                    f"Job exceeded the {config.max_job_timeout_seconds}s execution limit.",
                ) from exc

            await check_cancelled()
            await emit_stage("finalizing", "Checking converted file...", 88)

            validate_output_file(
                result.output_path,
                result.output_extension,
                allow_encrypted_pdf=result.allow_encrypted_pdf,
            )

            await emit_stage("uploading_result", "Saving file...", 94)
            output_id = uuid.uuid4().hex
            output_public_id = (
                f"{config.cloudinary_root_folder}/{device_id}/outputs/"
                f"{job_id}/{output_id}{result.output_extension}"
            )
            checksum = sha256_file(result.output_path)

            async def _warm_output_cache() -> None:
                if not hasattr(events, "cache_output_bytes"):
                    return
                with contextlib.suppress(Exception):
                    max_hot_bytes = 12 * 1024 * 1024
                    if result.output_path.stat().st_size <= max_hot_bytes:
                        raw_bytes = await asyncio.to_thread(result.output_path.read_bytes)
                        await events.cache_output_bytes(job_id, raw_bytes, ttl_seconds=1800)

            uploaded, _ = await asyncio.gather(
                storage.upload_private_raw(result.output_path, output_public_id),
                _warm_output_cache(),
            )

            duration_ms = int((time.monotonic() - started) * 1000)
            peak_rss_mb: float | None = None
            if "resource" in globals():
                rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                if rss_kb > 0:
                    peak_rss_mb = round(rss_kb / 1024.0, 1)

            logger.info(
                "job_conversion_completed",
                job_id=job_id,
                tool_id=tool_id,
                duration_ms=duration_ms,
                output_bytes=uploaded["bytes"],
                peak_rss_mb=peak_rss_mb,
                metadata=redact_sensitive(result.metadata),
            )
            completion_payload = {
                "outputPublicId": uploaded["publicId"],
                "outputFilename": result.output_filename,
                "outputExtension": result.output_extension,
                "outputMimeType": result.output_mime_type,
                "outputSizeBytes": uploaded["bytes"],
                "outputSha256": checksum,
                "processingDurationMs": duration_ms,
                "metadata": result.metadata,
            }
            await events.publish_stage(
                job_id,
                device_id,
                "completed",
                "Conversion completed.",
                extra=completion_payload,
            )
            # Pre-warm preview pages in Redis directly from local output before sandbox cleanup
            if not result.allow_encrypted_pdf:
                await prewarm_local_preview_cache(
                    job_id=job_id,
                    local_path=result.output_path,
                    ext=result.output_extension.lower(),
                    scratch_dir=sandbox.scratch_dir,
                    events=events,
                    worker_queue_name=config.worker_queue_name,
                )
            return completion_payload

    except PermanentJobError as exc:
        stage_name = "cancelled" if exc.code == "JOB_CANCELLED" else "failed"
        await events.publish_stage(
            job_id,
            device_id,
            stage_name,
            exc.message,
            extra={"errorCode": exc.code, "errorMessage": exc.message, "retryable": False},
        )
        logger.warning(
            "job_permanent_failure",
            job_id=job_id,
            tool_id=tool_id,
            code=exc.code,
            options=redact_sensitive(options),
        )
        raise UnrecoverableError(f"{exc.code}: {exc.message}") from exc
    except EngineError as exc:
        if is_final_attempt:
            await events.publish_stage(
                job_id,
                device_id,
                "failed",
                exc.message,
                extra={
                    "errorCode": exc.code,
                    "errorMessage": exc.message,
                    "retryable": exc.retryable,
                },
            )
        logger.warning("job_transient_failure", job_id=job_id, tool_id=tool_id, code=exc.code)
        raise
    except Exception as exc:
        if is_final_attempt:
            await events.publish_stage(
                job_id,
                device_id,
                "failed",
                "Unexpected internal conversion failure.",
                extra={
                    "errorCode": "CONVERSION_FAILED",
                    "errorMessage": "Unexpected internal conversion failure.",
                    "retryable": False,
                },
            )
        logger.exception("job_unexpected_failure", job_id=job_id, tool_id=tool_id)
        raise UnrecoverableError(f"CONVERSION_FAILED: {exc}") from exc


async def run_worker(config: EngineConfig, registry: ConverterRegistry) -> None:
    """Start a BullMQ Worker connected to Redis and handle graceful shutdown."""
    storage = CloudinaryStorageClient(config)
    events = RedisEventPublisher(config.redis_url)
    health_server = WorkerHealthServer(
        host=config.health_host,
        port=config.health_port,
        queue_name=config.worker_queue_name,
        concurrency=config.worker_concurrency,
    )
    await health_server.start()

    # Pre-initialize heavy singleton runtimes selectively by queue role
    if config.worker_queue_name == "convert-heavy":
        warmup_ocr_engine()
    elif config.worker_queue_name == "convert-office":
        warm_pool = get_warm_libreoffice_pool()
        if warm_pool.is_supported():
            with contextlib.suppress(Exception):
                await warm_pool.ensure_started()

    async def _processor(job: Any, _token: str) -> dict[str, Any]:
        max_attempts = int((job.opts or {}).get("attempts", 1))
        attempts_made = int(getattr(job, "attemptsMade", 0))
        is_final = (attempts_made + 1) >= max_attempts
        return await process_conversion_job(
            dict(job.data or {}),
            config=config,
            registry=registry,
            storage=storage,
            events=events,
            is_final_attempt=is_final,
        )

    worker = Worker(
        config.worker_queue_name,
        _processor,
        {
            "connection": config.redis_url,
            "concurrency": config.worker_concurrency,
        },
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, stop_event.set)

    logger.info(
        "worker_started",
        queue=config.worker_queue_name,
        concurrency=config.worker_concurrency,
        registered_tools=registry.list_registered_tools(),
    )
    try:
        await stop_event.wait()
    finally:
        await health_server.close()
        await worker.close()
        await storage.close()
        await events.close()
        await get_warm_libreoffice_pool().shutdown()
