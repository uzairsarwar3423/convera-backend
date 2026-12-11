"""Modular production-grade PDF to PowerPoint (`pdf-to-ppt`) reconstruction package."""

from convera_engine.converters.pdf_pptx.ir import (
    PptConversionQualityReport,
    SlideQualityMetrics,
    SlideStrategy,
)
from convera_engine.converters.pdf_pptx.qa import (
    evaluate_pptx_structure,
    verify_pptx_visual_quality,
)
from convera_engine.converters.pdf_pptx.slide_builder import build_pptx_from_pdf

__all__ = [
    "PptConversionQualityReport",
    "SlideQualityMetrics",
    "SlideStrategy",
    "build_pptx_from_pdf",
    "evaluate_pptx_structure",
    "verify_pptx_visual_quality",
]
