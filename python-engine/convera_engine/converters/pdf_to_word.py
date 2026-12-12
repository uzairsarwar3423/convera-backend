"""Tool 1: Production PDF to Word (`pdf-to-word`) reconstruction engine."""

from __future__ import annotations

import asyncio
import shutil
import time
from pathlib import Path
from typing import Any

import docx
import pdfplumber
import structlog

from convera_engine.converters.common import derive_output_filename
from convera_engine.converters.pdf_docx.inspector import (
    DocumentHeaderFooterSummary,
    PageProfile,
    inspect_pdf_document,
)
from convera_engine.converters.pdf_docx.layout_builder import build_docx_from_pdf
from convera_engine.converters.pdf_docx.pdf2docx_engine import (
    can_use_pdf2docx_for_document,
    convert_with_pdf2docx,
)
from convera_engine.converters.pdf_docx.qa_repair import evaluate_and_repair_pdf_to_word
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult

MAX_OCR_PAGES = 30
logger = structlog.get_logger(__name__)


def _verify_valid_docx_archive(path: Path) -> None:
    """Confirm generated DOCX exists, is non-empty, and opens cleanly via python-docx."""
    if not path.is_file() or path.stat().st_size == 0:
        raise PermanentJobError("OUTPUT_VALIDATION_FAILED", "Generated Word document is empty.")
    try:
        parsed = docx.Document(str(path))
        _ = len(parsed.sections)
    except Exception as exc:
        raise PermanentJobError(
            "OUTPUT_VALIDATION_FAILED",
            "Generated Word document failed structural integrity verification.",
        ) from exc


def _inspect_document(
    pdf_path: Path, ocr_mode: str
) -> tuple[list[PageProfile], DocumentHeaderFooterSummary]:
    with pdfplumber.open(str(pdf_path)) as pdf:
        return inspect_pdf_document(pdf, ocr_mode=ocr_mode)


async def convert_pdf_to_word(ctx: ConverterContext) -> ConverterResult:
    """Reconstruct an editable, layout-preserved .docx from digital, scanned, or mixed PDFs."""
    started = time.monotonic()
    src_spec = ctx.inputs[0]
    if src_spec.local_path is None:
        raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local PDF file.")

    ocr_mode = str(ctx.options.get("ocrMode", "auto")).lower()
    if ocr_mode not in {"auto", "force", "off"}:
        raise PermanentJobError("VALIDATION_ERROR", f"Unsupported ocrMode: {ocr_mode!r}")

    qa_mode = str(ctx.options.get("qaMode", "auto")).lower()
    if qa_mode not in {"auto", "report_only", "off"}:
        raise PermanentJobError("VALIDATION_ERROR", f"Unsupported qaMode: {qa_mode!r}")

    await ctx.emit_progress("converting", "Inspecting layout...", 21)
    ocr_cache: dict[tuple[int, str], list[Any]] = {}
    engine_pref = str(ctx.options.get("engine", "auto")).lower()

    out_name = derive_output_filename(
        ctx.options.get("outputFilename"), src_spec.filename, "", ".docx"
    )
    out_path = ctx.sandbox.safe_output_path(out_name)

    pages, hf_summary = await asyncio.to_thread(_inspect_document, src_spec.local_path, ocr_mode)
    metadata: dict[str, Any] | None = None

    if can_use_pdf2docx_for_document(pages, engine_preference=engine_pref):
        try:
            await ctx.emit_progress("converting", "Reconstructing document layout...", 45)
            metadata = await convert_with_pdf2docx(
                src_spec.local_path, out_path, pages, hf_summary
            )
            await asyncio.to_thread(_verify_valid_docx_archive, out_path)
        except Exception as exc:
            logger.warning(
                "pdf2docx_fallback_to_native",
                job_id=ctx.job_id,
                error=str(exc),
            )
            out_path.unlink(missing_ok=True)
            metadata = None

    if metadata is None:
        doc, metadata = await build_docx_from_pdf(
            pdf_path=src_spec.local_path,
            ctx=ctx,
            ocr_mode=ocr_mode,
            max_ocr_pages=MAX_OCR_PAGES,
            ocr_cache=ocr_cache,
        )
        await ctx.emit_progress("converting", "Writing Word file...", 83)
        await asyncio.to_thread(doc.save, str(out_path))
        await asyncio.to_thread(_verify_valid_docx_archive, out_path)
    else:
        await ctx.emit_progress("converting", "Writing Word file...", 83)

    async def _rebuild(fallback_pages: set[int], compact: float) -> tuple[Path, dict[str, Any]]:
        rebuilt_doc, rebuilt_meta = await build_docx_from_pdf(
            pdf_path=src_spec.local_path,
            ctx=ctx,
            ocr_mode=ocr_mode,
            max_ocr_pages=MAX_OCR_PAGES,
            visual_fallback_pages=fallback_pages,
            compact_scale=compact,
            ocr_cache=ocr_cache,
        )
        candidate = ctx.sandbox.scratch_dir / f"{out_path.stem}_repaired.docx"
        await asyncio.to_thread(rebuilt_doc.save, str(candidate))
        await asyncio.to_thread(_verify_valid_docx_archive, candidate)
        return (candidate, rebuilt_meta)

    selected_path, final_meta, qa_report = await evaluate_and_repair_pdf_to_word(
        pdf_path=src_spec.local_path,
        docx_path=out_path,
        build_metadata=metadata,
        ctx=ctx,
        rebuild_fn=_rebuild,
        qa_mode=qa_mode,
    )
    if selected_path != out_path:
        shutil.move(str(selected_path), str(out_path))
        await asyncio.to_thread(_verify_valid_docx_archive, out_path)

    if qa_report is not None:
        final_meta["qualityReport"] = qa_report.to_metadata()
    else:
        final_meta["qualityReport"] = None

    await ctx.emit_progress("finalizing", "Finalizing validated Word document...", 95)
    duration_ms = int((time.monotonic() - started) * 1000)
    final_meta["durationMs"] = duration_ms
    logger.info(
        "pdf_to_word_completed",
        job_id=ctx.job_id,
        duration_ms=duration_ms,
        input_bytes=src_spec.local_path.stat().st_size,
        output_bytes=out_path.stat().st_size,
        pages=final_meta.get("pages"),
        tables_count=final_meta.get("tablesCount"),
        images_count=final_meta.get("imagesCount"),
        ocr_pages_used=final_meta.get("ocrPagesUsed"),
        visual_similarity=(qa_report.visual_similarity if qa_report else None),
        editability_score=(qa_report.editability_score if qa_report else None),
    )

    return ConverterResult(
        output_path=out_path,
        output_filename=out_name,
        output_extension=".docx",
        output_mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        metadata=final_meta,
    )
