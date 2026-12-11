"""Structural integrity checks and LibreOffice visual regression QA for PDF -> PPTX."""

from __future__ import annotations

import shutil
import statistics
from pathlib import Path

import pdfplumber
import pptx
import pypdfium2 as pdfium
import structlog

from convera_engine.converters.pdf_docx.qa_repair import (
    _compute_ssim_and_psnr,
    _render_pdf_page_rgb,
)
from convera_engine.converters.pdf_pptx.ir import (
    PptConversionQualityReport,
    SlideQualityMetrics,
)
from convera_engine.core.errors import PermanentJobError
from convera_engine.libreoffice.runner import LibreOfficeRunner
from convera_engine.libreoffice.warm_pool import get_warm_libreoffice_pool

logger = structlog.get_logger(__name__)


def _collect_pptx_slide_stats(slide: pptx.slide.Slide) -> tuple[str, int, int, int]:
    """Return concatenated slide text, textbox count, table count, and image shape count."""
    chunks: list[str] = []
    text_boxes = 0
    tables = 0
    images = 0

    for shape in slide.shapes:
        if shape.has_table:
            tables += 1
            for row in shape.table.rows:
                for cell in row.cells:
                    txt = (cell.text or "").strip()
                    if txt:
                        chunks.append(txt)
        elif shape.shape_type == 13:  # PICTURE
            images += 1
        elif shape.has_text_frame:
            txt = (shape.text_frame.text or "").strip()
            if txt:
                text_boxes += 1
                chunks.append(txt)

    return (" ".join(chunks), text_boxes, tables, images)


def evaluate_pptx_structure(
    *,
    out_pptx: Path,
    orig_page_words: list[set[str]],
    slide_strategies: list[tuple[str, str]],
    ocr_slides: int,
    visual_fallback_slides: list[int],
    mode: str,
) -> PptConversionQualityReport:
    """Validate generated PPTX opens cleanly and measure text retention & editability."""
    try:
        prs = pptx.Presentation(str(out_pptx))
    except Exception as exc:
        raise PermanentJobError(
            "CONVERSION_FAILED", f"Generated PPTX output failed structural validation: {exc}"
        ) from exc

    orig_pages = len(orig_page_words)
    slide_count = len(prs.slides)
    if slide_count <= 0:
        raise PermanentJobError("CONVERSION_FAILED", "Generated PPTX contains zero slides.")
    if slide_count != orig_pages:
        raise PermanentJobError(
            "CONVERSION_FAILED",
            f"Slide count mismatch: expected {orig_pages}, got {slide_count}.",
        )

    per_slide: list[SlideQualityMetrics] = []
    recalls: list[float] = []
    total_boxes = 0
    total_tables = 0
    total_images = 0
    editable_count = 0

    for idx, slide in enumerate(prs.slides):
        cls_label, strategy = (
            slide_strategies[idx] if idx < len(slide_strategies) else ("unknown", "editable_native")
        )
        slide_text, boxes, tables, imgs = _collect_pptx_slide_stats(slide)
        if boxes == 0 and tables == 0 and imgs == 0:
            raise PermanentJobError(
                "CONVERSION_FAILED",
                f"Slide {idx + 1} in generated PPTX is completely empty.",
            )

        total_boxes += boxes
        total_tables += tables
        total_images += imgs
        if strategy != "visual_fallback" and (boxes > 0 or tables > 0):
            editable_count += 1

        emitted_tokens = {tok.lower() for tok in slide_text.split() if tok.strip()}
        orig_tokens = orig_page_words[idx] if idx < len(orig_page_words) else set()
        if orig_tokens:
            recall = len(orig_tokens & emitted_tokens) / len(orig_tokens)
            recalls.append(recall)
        else:
            recall = 1.0

        per_slide.append(
            SlideQualityMetrics(
                slide_index=idx,
                classification=cls_label,
                strategy=strategy,  # type: ignore[arg-type]
                orig_word_count=len(orig_tokens),
                emitted_word_count=len(emitted_tokens),
                text_recall=round(recall, 4),
                table_count=tables,
                image_count=imgs,
                text_box_count=boxes,
            )
        )

    text_acc = float(statistics.mean(recalls)) if recalls else (0.0 if mode == "images" else 1.0)
    editability = editable_count / max(slide_count, 1)

    limitations: list[str] = []
    if mode == "images":
        limitations.append("Output generated in image mode (non-editable slide snapshots).")
    elif visual_fallback_slides:
        limitations.append(
            f"Visual fallback used on slide(s) {visual_fallback_slides} to keep complex artwork."
        )
    if ocr_slides > 0:
        limitations.append(f"OCR applied to {ocr_slides} scanned page(s); review recognized text.")

    return PptConversionQualityReport(
        orig_pages=orig_pages,
        slide_count=slide_count,
        page_parity=(slide_count == orig_pages),
        editable_slides=editable_count,
        ocr_slides=ocr_slides,
        visual_fallback_slides=tuple(visual_fallback_slides),
        total_text_boxes=total_boxes,
        total_tables=total_tables,
        total_images=total_images,
        text_preservation_ratio=text_acc,
        editability_score=editability,
        mean_ssim=None,
        min_ssim=None,
        limitations=tuple(limitations),
    )


async def verify_pptx_visual_quality(
    *,
    orig_pdf: Path,
    out_pptx: Path,
    scratch_dir: Path,
    dpi: int = 96,
) -> tuple[float, float, float]:
    """Render PPTX via LibreOffice Impress & measure (mean_ssim, min_ssim, mean_psnr) vs source."""
    out_dir = scratch_dir / "qa_pptx_render"
    out_dir.mkdir(parents=True, exist_ok=True)
    rendered_pdf = out_dir / f"{out_pptx.stem}.pdf"

    warm = get_warm_libreoffice_pool()
    rendered_ok = False
    if warm.is_supported():
        rendered_ok = await warm.convert_to_pdf(out_pptx, rendered_pdf, timeout_seconds=120)
    if not rendered_ok and (shutil.which("libreoffice") or shutil.which("soffice")):
        runner = LibreOfficeRunner(timeout_seconds=120)
        rendered_pdf = await runner.convert(
            out_pptx, out_dir, "pdf", profile_base_dir=scratch_dir
        )
        rendered_ok = rendered_pdf.is_file() and rendered_pdf.stat().st_size > 0

    if not rendered_ok:
        return (0.0, 0.0, 0.0)

    orig_doc = pdfium.PdfDocument(str(orig_pdf))
    conv_doc = pdfium.PdfDocument(str(rendered_pdf))
    try:
        n = min(len(orig_doc), len(conv_doc))
        if n <= 0:
            return (0.0, 0.0, 0.0)
        ssims: list[float] = []
        psnrs: list[float] = []
        for idx in range(n):
            im1 = _render_pdf_page_rgb(orig_doc, idx, dpi=dpi)
            im2 = _render_pdf_page_rgb(conv_doc, idx, dpi=dpi)
            ssim, psnr = _compute_ssim_and_psnr(im1, im2)
            ssims.append(ssim)
            psnrs.append(psnr)
        return (
            float(statistics.mean(ssims)),
            float(min(ssims)),
            float(statistics.mean(psnrs)),
        )
    finally:
        orig_doc.close()
        conv_doc.close()


def extract_digital_page_word_sets(pdf_path: Path) -> list[set[str]]:
    """Collect normalized per-page word sets for fast structural QA recall checks."""
    out: list[set[str]] = []
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            words = page.extract_words() or []
            out.append(
                {
                    str(w.get("text", "")).strip().lower()
                    for w in words
                    if str(w.get("text", "")).strip()
                }
            )
    return out
