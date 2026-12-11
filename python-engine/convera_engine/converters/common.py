"""Shared filename and page-range helpers for Convera converters."""

from __future__ import annotations

import re
from pathlib import Path

from convera_engine.core.errors import PermanentJobError

SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9._-]+")
UNICODE_DASH_RE = re.compile(r"[\u2012\u2013\u2014\u2015\u2212]")


def normalize_page_range(range_expr: str) -> str:
    """Normalize whitespace and typographic dashes in a user-entered page range."""
    cleaned = UNICODE_DASH_RE.sub("-", range_expr or "")
    cleaned = re.sub(r"\s*-\s*", "-", cleaned)
    cleaned = re.sub(r"\s*,\s*", ",", cleaned)
    return cleaned.strip(" ,")


def derive_output_filename(
    custom_name: object,
    source_filename: str,
    default_suffix: str,
    target_ext: str,
) -> str:
    """Build a safe sanitized output filename preserving the target extension."""
    ext = target_ext if target_ext.startswith(".") else f".{target_ext}"
    if isinstance(custom_name, str) and custom_name.strip():
        base = Path(custom_name.strip()).name
        stem = Path(base).stem if base.lower().endswith(ext.lower()) else base
    else:
        source_stem = Path(source_filename).stem or "converted"
        stem = f"{source_stem}{default_suffix}"

    cleaned_stem = SAFE_NAME_RE.sub("_", stem).strip("._") or "converted"
    return f"{cleaned_stem[:140]}{ext}"


def parse_page_range(range_expr: str, total_pages: int) -> list[int]:
    """Parse 1-based page range string like '1-3, 5' into ordered 0-based page indices."""
    normalized = normalize_page_range(range_expr)
    if not normalized:
        raise PermanentJobError("INVALID_PAGE_RANGE", "Page range expression cannot be empty.")

    indices: list[int] = []
    seen: set[int] = set()

    for raw_part in normalized.split(","):
        part = raw_part.strip()
        if not part:
            raise PermanentJobError("INVALID_PAGE_RANGE", f"Malformed page range: {range_expr!r}")

        if "-" in part:
            bounds = part.split("-")
            if len(bounds) != 2 or not bounds[0].isdigit() or not bounds[1].isdigit():
                raise PermanentJobError("INVALID_PAGE_RANGE", f"Invalid range token: {part!r}")
            start, end = int(bounds[0]), int(bounds[1])
            if start < 1 or end < start or end > total_pages:
                raise PermanentJobError(
                    "INVALID_PAGE_RANGE",
                    f"Page range {start}-{end} is out of bounds (1-{total_pages}).",
                )
            for page_num in range(start, end + 1):
                zero_idx = page_num - 1
                if zero_idx not in seen:
                    seen.add(zero_idx)
                    indices.append(zero_idx)
        else:
            if not part.isdigit():
                raise PermanentJobError("INVALID_PAGE_RANGE", f"Invalid page number: {part!r}")
            page_num = int(part)
            if page_num < 1 or page_num > total_pages:
                raise PermanentJobError(
                    "INVALID_PAGE_RANGE",
                    f"Page {page_num} is out of bounds (1-{total_pages}).",
                )
            zero_idx = page_num - 1
            if zero_idx not in seen:
                seen.add(zero_idx)
                indices.append(zero_idx)

    if not indices:
        raise PermanentJobError("INVALID_PAGE_RANGE", "No valid pages selected.")
    return indices
