"""Modular PDF-to-DOCX document reconstruction package."""

from convera_engine.converters.pdf_docx.inspector import (
    DocumentHeaderFooterSummary,
    PageProfile,
    inspect_pdf_document,
)
from convera_engine.converters.pdf_docx.layout_builder import build_docx_from_pdf

__all__ = [
    "DocumentHeaderFooterSummary",
    "PageProfile",
    "build_docx_from_pdf",
    "inspect_pdf_document",
]
