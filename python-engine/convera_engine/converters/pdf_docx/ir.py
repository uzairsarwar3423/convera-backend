"""Intermediate Representation (IR) and quality report models for PDF -> DOCX reconstruction."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

PageKind = Literal[
    "digital_flow",
    "digital_fixed_slide",
    "digital_image_page",
    "table_heavy",
    "multi_column",
    "diagram_graphic",
    "mixed_hybrid",
    "scanned_text",
]

ReconstructionMode = Literal[
    "native_editable",
    "hybrid_editable_plus_diagrams",
    "visual_fallback",
]

ScriptMode = Literal["normal", "superscript", "subscript"]


@dataclass(frozen=True, slots=True)
class PageQualityMetrics:
    """Measured visual, structural, and editability metrics for a single converted page."""

    page_index: int
    page_kind: PageKind
    reconstruction_mode: ReconstructionMode
    ssim: float
    psnr: float
    orig_word_count: int
    conv_word_count: int
    text_recall: float
    page_size_match: bool
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ConversionQualityReport:
    """Separated multi-dimensional QA report attached to every PDF -> DOCX conversion."""

    visual_similarity: float
    mean_psnr: float
    text_accuracy: float
    formatting_preservation: float
    table_accuracy: float
    image_preservation: float
    editability_score: float
    orig_pages: int
    converted_pages: int
    page_parity: bool
    repaired_pages: tuple[int, ...]
    visual_fallback_pages: tuple[int, ...]
    page_reports: tuple[PageQualityMetrics, ...]
    limitations: tuple[str, ...]

    def to_metadata(self) -> dict[str, object]:
        """Serialize compact, user-safe QA summary fields for job metadata & structured logs."""
        return {
            "visualSimilarity": self.visual_similarity,
            "meanPsnr": self.mean_psnr,
            "textAccuracy": self.text_accuracy,
            "formattingPreservation": self.formatting_preservation,
            "tableAccuracy": self.table_accuracy,
            "imagePreservation": self.image_preservation,
            "editabilityScore": self.editability_score,
            "origPages": self.orig_pages,
            "convertedPages": self.converted_pages,
            "pageParity": self.page_parity,
            "repairedPages": list(self.repaired_pages),
            "visualFallbackPages": list(self.visual_fallback_pages),
            "limitations": list(self.limitations),
        }
