"""Tool 3: Enterprise-grade PDF to PowerPoint (`pdf-to-ppt`) conversion engine."""

from __future__ import annotations

import os
import time

import structlog

from convera_engine.converters.common import derive_output_filename
from convera_engine.converters.pdf_pptx.qa import (
    evaluate_pptx_structure,
    verify_pptx_visual_quality,
)
from convera_engine.converters.pdf_pptx.slide_builder import build_pptx_from_pdf
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult
from convera_engine.security.validators import validate_output_file, validate_pdf_safety

logger = structlog.get_logger(__name__)

MAX_PPT_PAGES = 100


async def convert_pdf_to_ppt(ctx: ConverterContext) -> ConverterResult:
    """Convert PDF pages into editable slides, hybrid OCR slides, or visual slide snapshots."""
    started = time.monotonic()
    src_spec = ctx.inputs[0]
    if src_spec.local_path is None:
        raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local PDF input.")

    mode = str(ctx.options.get("mode", "editable")).lower()
    if mode not in {"editable", "images"}:
        raise PermanentJobError("INVALID_JOB_OPTIONS", f"Unsupported pdf-to-ppt mode: {mode!r}")

    await ctx.emit_progress("converting", "Validating PDF document...", 12)
    page_count = validate_pdf_safety(
        src_spec.local_path,
        max_pages=MAX_PPT_PAGES,
        allow_encrypted=False,
    )

    out_name = derive_output_filename(
        ctx.options.get("outputFilename"), src_spec.filename, "", ".pptx"
    )
    out_path = ctx.sandbox.safe_output_path(out_name)

    await ctx.check_cancelled()
    build_info = await build_pptx_from_pdf(
        ctx=ctx,
        pdf_path=src_spec.local_path,
        out_path=out_path,
        mode=mode,
    )

    await ctx.emit_progress("converting", "Validating PowerPoint output...", 90)
    validate_output_file(out_path, ".pptx")

    report = evaluate_pptx_structure(
        out_pptx=out_path,
        orig_page_words=build_info["origPageWords"],  # type: ignore[arg-type]
        slide_strategies=build_info["slideStrategies"],  # type: ignore[arg-type]
        ocr_slides=int(build_info["ocrPagesUsed"]),  # type: ignore[arg-type]
        visual_fallback_slides=build_info["visualFallbackPages"],  # type: ignore[arg-type]
        mode=mode,
    )

    mean_ssim: float | None = None
    min_ssim: float | None = None
    if os.getenv("CONVERA_PPT_DEEP_QA", "0") == "1" and page_count <= 15:
        mean_s, min_s, _ = await verify_pptx_visual_quality(
            orig_pdf=src_spec.local_path,
            out_pptx=out_path,
            scratch_dir=ctx.sandbox.scratch_dir,
        )
        if mean_s > 0.0:
            mean_ssim = mean_s
            min_ssim = min_s

    duration_ms = int((time.monotonic() - started) * 1000)
    metadata: dict[str, object] = {
        **report.to_metadata(),
        "mode": mode,
        "durationMs": duration_ms,
    }
    if mean_ssim is not None:
        metadata["visualSimilarity"] = round(mean_ssim, 4)
    if min_ssim is not None:
        metadata["minSlideSsim"] = round(min_ssim, 4)

    logger.info(
        "pdf_to_ppt_completed",
        job_id=ctx.job_id,
        duration_ms=duration_ms,
        input_bytes=src_spec.local_path.stat().st_size,
        output_bytes=out_path.stat().st_size,
        **metadata,
    )

    return ConverterResult(
        output_path=out_path,
        output_filename=out_name,
        output_extension=".pptx",
        output_mime_type=(
            "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        ),
        metadata=metadata,
    )
