"""Intermediate representation models and QA reports for modular PDF -> PPTX conversion."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

SlideStrategy = Literal["editable_native", "hybrid_ocr_editable", "visual_fallback"]


@dataclass(frozen=True, slots=True)
class SlideQualityMetrics:
    """Measured visual, structural, and editability metrics for a single converted slide."""

    slide_index: int
    classification: str
    strategy: SlideStrategy
    orig_word_count: int
    emitted_word_count: int
    text_recall: float
    table_count: int
    image_count: int
    text_box_count: int
    ssim: float | None = None
    psnr: float | None = None


@dataclass(frozen=True, slots=True)
class PptConversionQualityReport:
    """Separated multi-dimensional QA report for PDF -> PPTX conversion."""

    orig_pages: int
    slide_count: int
    page_parity: bool
    editable_slides: int
    ocr_slides: int
    visual_fallback_slides: tuple[int, ...]
    total_text_boxes: int
    total_tables: int
    total_images: int
    text_preservation_ratio: float
    editability_score: float
    mean_ssim: float | None
    min_ssim: float | None
    limitations: tuple[str, ...]

    def to_metadata(self) -> dict[str, object]:
        """Serialize compact, user-safe metrics matching existing metadata conventions."""
        meta: dict[str, object] = {
            "slideCount": self.slide_count,
            "origPages": self.orig_pages,
            "pageParity": self.page_parity,
            "editableSlides": self.editable_slides,
            "ocrPagesUsed": self.ocr_slides,
            "visualFallbackPages": list(self.visual_fallback_slides),
            "textBoxes": self.total_text_boxes,
            "tables": self.total_tables,
            "images": self.total_images,
            "textAccuracy": round(self.text_preservation_ratio, 4),
            "editabilityScore": round(self.editability_score, 4),
            "limitations": list(self.limitations),
        }
        if self.mean_ssim is not None:
            meta["visualSimilarity"] = round(self.mean_ssim, 4)
        if self.min_ssim is not None:
            meta["minSlideSsim"] = round(self.min_ssim, 4)
        return meta
