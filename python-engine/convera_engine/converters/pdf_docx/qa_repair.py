"""Automated LibreOffice visual + structural QA and bounded self-repair for PDF -> DOCX."""

from __future__ import annotations

import asyncio
import shutil
import statistics
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pdfplumber
import pypdfium2 as pdfium
import structlog

from convera_engine.converters.pdf_docx.ir import (
    ConversionQualityReport,
    PageKind,
    PageQualityMetrics,
    ReconstructionMode,
)
from convera_engine.core.registry import ConverterContext
from convera_engine.libreoffice.runner import LibreOfficeRunner
from convera_engine.libreoffice.warm_pool import get_warm_libreoffice_pool

logger = structlog.get_logger(__name__)


async def render_docx_to_pdf_for_qa(
    docx_path: Path,
    scratch_dir: Path,
    *,
    tag: str = "qa",
    timeout_seconds: int = 90,
) -> Path | None:
    """Render DOCX -> PDF via warm LibreOffice pool or isolated runner; None if unavailable."""
    out_dir = scratch_dir / f"qa_render_{tag}"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_pdf = out_dir / f"{docx_path.stem}.pdf"

    warm_pool = get_warm_libreoffice_pool()
    if warm_pool.is_supported():
        ok = await warm_pool.convert_to_pdf(
            docx_path, out_pdf, timeout_seconds=timeout_seconds
        )
        if ok and out_pdf.is_file() and out_pdf.stat().st_size > 0:
            return out_pdf

    if not (shutil.which("libreoffice") or shutil.which("soffice")):
        return None

    runner = LibreOfficeRunner(timeout_seconds=timeout_seconds)
    try:
        rendered = await runner.convert(
            docx_path, out_dir, "pdf", profile_base_dir=scratch_dir
        )
        return rendered if rendered.is_file() and rendered.stat().st_size > 0 else None
    except Exception as exc:
        logger.warning("qa_libreoffice_render_skipped", reason=str(exc))
        return None


def _render_pdf_page_rgb(
    pdfium_doc: pdfium.PdfDocument,
    page_index: int,
    dpi: int = 96,
) -> np.ndarray:
    """Render a single PDF page onto an opaque white RGB numpy uint8 array."""
    rendered = pdfium_doc[page_index].render(scale=dpi / 72.0, rotation=0)
    pil_img = rendered.to_pil()
    try:
        rgb = pil_img.convert("RGB")
        return np.asarray(rgb, dtype=np.uint8)
    finally:
        pil_img.close()


def _compute_ssim_and_psnr(orig_rgb: np.ndarray, conv_rgb: np.ndarray) -> tuple[float, float]:
    """Compute Wang et al. Gaussian-windowed luminance SSIM and PSNR at matching sizes."""
    if orig_rgb.shape[:2] != conv_rgb.shape[:2]:
        conv_rgb = cv2.resize(
            conv_rgb,
            (orig_rgb.shape[1], orig_rgb.shape[0]),
            interpolation=cv2.INTER_AREA,
        )

    gray1 = cv2.cvtColor(orig_rgb, cv2.COLOR_RGB2GRAY).astype(np.float64)
    gray2 = cv2.cvtColor(conv_rgb, cv2.COLOR_RGB2GRAY).astype(np.float64)

    mse = float(np.mean((gray1 - gray2) ** 2))
    psnr = 60.0 if mse < 1e-6 else min(60.0, float(10.0 * np.log10((255.0**2) / mse)))

    c1 = (0.01 * 255.0) ** 2
    c2 = (0.03 * 255.0) ** 2
    mu1 = cv2.GaussianBlur(gray1, (11, 11), 1.5)
    mu2 = cv2.GaussianBlur(gray2, (11, 11), 1.5)
    mu1_sq = mu1 * mu1
    mu2_sq = mu2 * mu2
    mu1_mu2 = mu1 * mu2

    sigma1_sq = np.maximum(0.0, cv2.GaussianBlur(gray1 * gray1, (11, 11), 1.5) - mu1_sq)
    sigma2_sq = np.maximum(0.0, cv2.GaussianBlur(gray2 * gray2, (11, 11), 1.5) - mu2_sq)
    sigma12 = cv2.GaussianBlur(gray1 * gray2, (11, 11), 1.5) - mu1_mu2

    num = (2.0 * mu1_mu2 + c1) * (2.0 * sigma12 + c2)
    den = (mu1_sq + mu2_sq + c1) * (sigma1_sq + sigma2_sq + c2)
    ssim_map = num / np.maximum(den, 1e-12)
    ssim_val = max(0.0, min(1.0, float(np.mean(ssim_map))))
    return (round(ssim_val, 4), round(psnr, 2))


def _tokenize_words(text: str) -> list[str]:
    cleaned = "".join(ch.lower() if ch.isalnum() else " " for ch in text)
    return [tok for tok in cleaned.split() if tok]


def _word_recall(orig_text: str, conv_text: str) -> float:
    orig_words = _tokenize_words(orig_text)
    if not orig_words:
        return 1.0
    conv_words = _tokenize_words(conv_text)
    c_orig = Counter(orig_words)
    c_conv = Counter(conv_words)
    matched = sum((c_orig & c_conv).values())
    return round(min(1.0, matched / max(len(orig_words), 1)), 4)


def _select_sample_indices(total_pages: int, max_samples: int) -> list[int]:
    if total_pages <= max_samples:
        return list(range(total_pages))
    step = (total_pages - 1) / max(max_samples - 1, 1)
    indices = {0, total_pages - 1}
    for i in range(max_samples):
        indices.add(int(round(i * step)))
    return sorted(indices)


def _analyze_rendered_pair(
    orig_pdf: Path,
    rendered_pdf: Path,
    build_metadata: dict[str, Any],
    *,
    repaired_pages: tuple[int, ...] = (),
    max_sample_pages: int = 16,
) -> tuple[ConversionQualityReport, dict[str, Any]]:
    """Compare original PDF and rendered DOCX-PDF across visual, text, and pagination axes."""
    page_modes_raw: dict[str, ReconstructionMode] = build_metadata.get("pageModes", {})
    page_kinds_raw: dict[str, PageKind] = build_metadata.get("pageKinds", {})
    visual_fallback_raw = tuple(int(p) for p in build_metadata.get("visualFallbackPages", []))

    page_metrics: list[PageQualityMetrics] = []
    promote_fallback: set[int] = set()
    limitations: list[str] = []

    with (
        pdfplumber.open(str(orig_pdf)) as orig_p,
        pdfplumber.open(str(rendered_pdf)) as conv_p,
    ):
        orig_pages = len(orig_p.pages)
        conv_pages = len(conv_p.pages)
        page_parity = orig_pages == conv_pages

        pdfium_orig = pdfium.PdfDocument(str(orig_pdf))
        pdfium_conv = pdfium.PdfDocument(str(rendered_pdf))
        try:
            sample_indices = _select_sample_indices(orig_pages, max_sample_pages)
            for idx in sample_indices:
                p_kind: PageKind = page_kinds_raw.get(str(idx), "digital_flow")
                p_mode: ReconstructionMode = page_modes_raw.get(str(idx), "native_editable")
                orig_page = orig_p.pages[idx]
                orig_txt = orig_page.extract_text() or ""
                orig_wc = len(_tokenize_words(orig_txt))

                if idx >= conv_pages:
                    page_metrics.append(
                        PageQualityMetrics(
                            page_index=idx,
                            page_kind=p_kind,
                            reconstruction_mode=p_mode,
                            ssim=0.0,
                            psnr=0.0,
                            orig_word_count=orig_wc,
                            conv_word_count=0,
                            text_recall=0.0,
                            page_size_match=False,
                            issues=("missing_converted_page",),
                        )
                    )
                    continue

                conv_page = conv_p.pages[idx]
                conv_txt = conv_page.extract_text() or ""
                conv_wc = len(_tokenize_words(conv_txt))
                size_match = (
                    abs(float(orig_page.width) - float(conv_page.width)) <= 8.0
                    and abs(float(orig_page.height) - float(conv_page.height)) <= 8.0
                )

                orig_rgb = awaitable_noop_render(pdfium_orig, idx)
                conv_rgb = awaitable_noop_render(pdfium_conv, idx)
                ssim_val, psnr_val = _compute_ssim_and_psnr(orig_rgb, conv_rgb)
                recall = 1.0 if p_mode == "visual_fallback" else _word_recall(orig_txt, conv_txt)

                issues: list[str] = []
                if not size_match:
                    issues.append("page_size_mismatch")
                if not page_parity:
                    issues.append("pagination_drift")
                if ssim_val < 0.48:
                    issues.append("low_visual_similarity")
                if p_mode != "visual_fallback" and recall < 0.78 and orig_wc >= 15:
                    issues.append("text_recall_drop")

                if (
                    p_mode != "visual_fallback"
                    and ssim_val < 0.42
                    and (
                        p_kind in {"digital_fixed_slide", "mixed_hybrid", "table_heavy"}
                        or recall < 0.65
                    )
                ):
                    promote_fallback.add(idx)

                page_metrics.append(
                    PageQualityMetrics(
                        page_index=idx,
                        page_kind=p_kind,
                        reconstruction_mode=p_mode,
                        ssim=ssim_val,
                        psnr=psnr_val,
                        orig_word_count=orig_wc,
                        conv_word_count=conv_wc,
                        text_recall=recall,
                        page_size_match=size_match,
                        issues=tuple(issues),
                    )
                )
        finally:
            pdfium_orig.close()
            pdfium_conv.close()

    ssims = [m.ssim for m in page_metrics] or [0.0]
    psnrs = [m.psnr for m in page_metrics] or [0.0]
    recalls = [m.text_recall for m in page_metrics] or [0.0]
    size_matches = sum(1 for m in page_metrics if m.page_size_match) / max(len(page_metrics), 1)

    mode_weights = {
        "native_editable": 1.0,
        "hybrid_editable_plus_diagrams": 0.85,
        "visual_fallback": 0.15,
    }
    editability = sum(
        mode_weights.get(page_modes_raw.get(str(i), "native_editable"), 0.85)
        for i in range(orig_pages)
    ) / max(orig_pages, 1)

    visual_sim = round(statistics.mean(ssims), 4)
    mean_psnr = round(statistics.mean(psnrs), 2)
    text_acc = round(statistics.mean(recalls), 4)
    fmt_score = round(min(1.0, visual_sim * 0.65 + size_matches * 0.35), 4)
    table_score = round(
        visual_sim if build_metadata.get("tablesCount", 0) > 0 else max(visual_sim, text_acc), 4
    )
    image_score = round(
        visual_sim if build_metadata.get("imagesCount", 0) > 0 else 1.0, 4
    )

    if visual_fallback_raw:
        limitations.append(
            f"{len(visual_fallback_raw)} diagram/unparseable page(s) kept as visual layers."
        )
    if not page_parity:
        limitations.append(
            f"Pagination shifted from {orig_pages} PDF pages to {conv_pages} Word pages."
        )

    report = ConversionQualityReport(
        visual_similarity=visual_sim,
        mean_psnr=mean_psnr,
        text_accuracy=text_acc,
        formatting_preservation=fmt_score,
        table_accuracy=table_score,
        image_preservation=image_score,
        editability_score=round(editability, 4),
        orig_pages=orig_pages,
        converted_pages=conv_pages,
        page_parity=page_parity,
        repaired_pages=repaired_pages,
        visual_fallback_pages=visual_fallback_raw,
        page_reports=tuple(page_metrics),
        limitations=tuple(limitations),
    )

    overflow = conv_pages > orig_pages
    compact_val = (0.88 if orig_pages > 25 else 0.80) if overflow else 1.0
    needs_repair = (overflow and orig_pages <= 25) or bool(promote_fallback)
    repair_plan = {
        "needsRepair": needs_repair,
        "compactScale": compact_val,
        "promoteFallbackPages": sorted(promote_fallback),
        "overflow": overflow,
    }
    return (report, repair_plan)


def awaitable_noop_render(pdfium_doc: pdfium.PdfDocument, idx: int) -> np.ndarray:
    return _render_pdf_page_rgb(pdfium_doc, idx, dpi=96)


def _overall_rank_score(report: ConversionQualityReport) -> float:
    page_diff_frac = abs(report.converted_pages - report.orig_pages) / max(report.orig_pages, 1)
    parity_bonus = 0.25 if report.page_parity else -0.45 * page_diff_frac
    return report.visual_similarity * 0.60 + report.text_accuracy * 0.40 + parity_bonus


async def evaluate_and_repair_pdf_to_word(
    *,
    pdf_path: Path,
    docx_path: Path,
    build_metadata: dict[str, Any],
    ctx: ConverterContext,
    rebuild_fn: Callable[[set[int], float], Awaitable[tuple[Path, dict[str, Any]]]],
    qa_mode: str = "auto",
) -> tuple[Path, dict[str, Any], ConversionQualityReport | None]:
    """Run bounded LibreOffice QA comparison and perform at most one targeted repair pass."""
    if qa_mode == "off":
        return (docx_path, build_metadata, None)

    orig_pages = int(build_metadata.get("pageCount") or build_metadata.get("pages") or 0)
    if (
        qa_mode == "auto"
        and build_metadata.get("engine") == "pdf2docx"
        and orig_pages > 25
    ):
        return (docx_path, build_metadata, None)

    await ctx.emit_progress("finalizing", "Validating layout and pagination quality...", 86)
    rendered_pdf = await render_docx_to_pdf_for_qa(
        docx_path, ctx.sandbox.scratch_dir, tag="pass0", timeout_seconds=75
    )
    if rendered_pdf is None:
        return (docx_path, build_metadata, None)

    report, plan = await asyncio.to_thread(
        _analyze_rendered_pair, pdf_path, rendered_pdf, build_metadata
    )

    if not plan["needsRepair"] or qa_mode == "report_only":
        return (docx_path, build_metadata, report)

    # Bounded single repair pass (never infinite retry)
    promoted = set(int(p) for p in plan["promoteFallbackPages"])
    existing_fallback = set(int(p) for p in build_metadata.get("visualFallbackPages", []))
    target_fallback = existing_fallback | promoted
    compact_scale = float(plan["compactScale"])

    await ctx.emit_progress("finalizing", "Refining page breaks and visual alignment...", 90)
    repaired_docx, repaired_meta = await rebuild_fn(target_fallback, compact_scale)
    repaired_pdf = await render_docx_to_pdf_for_qa(
        repaired_docx, ctx.sandbox.scratch_dir, tag="pass1", timeout_seconds=75
    )
    if repaired_pdf is None:
        return (docx_path, build_metadata, report)

    overflow_pages = set(range(report.orig_pages)) if plan["overflow"] else set()
    repaired_indices = tuple(sorted(promoted | overflow_pages))
    report_repaired, _ = await asyncio.to_thread(
        _analyze_rendered_pair,
        pdf_path,
        repaired_pdf,
        repaired_meta,
        repaired_pages=repaired_indices,
    )

    if _overall_rank_score(report_repaired) > _overall_rank_score(report) + 1e-4:
        logger.info(
            "pdf_docx_qa_repaired",
            before_ssim=report.visual_similarity,
            after_ssim=report_repaired.visual_similarity,
            before_pages=report.converted_pages,
            after_pages=report_repaired.converted_pages,
            repaired_count=len(repaired_indices),
        )
        return (repaired_docx, repaired_meta, report_repaired)

    return (docx_path, build_metadata, report)


def summarize_page_reports(report: ConversionQualityReport) -> list[dict[str, Any]]:
    """Return serializable per-page metric dicts for offline benchmarks and diagnostics."""
    return [asdict(item) for item in report.page_reports]
