"""High-fidelity table extraction and editable Word table reconstruction."""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import docx
import pdfplumber
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt
from PIL import Image

from convera_engine.converters.ocr_helper import OcrLine
from convera_engine.converters.pdf_docx.ir import ScriptMode
from convera_engine.converters.pdf_docx.styling import (
    StyledTextRun,
    append_styled_runs,
    infer_paragraph_alignment,
    is_dark_color,
    is_monospace_font,
    is_near_white,
    normalize_pdf_font,
    pdf_color_to_rgb,
    rgb_luminance,
    rgb_to_hex,
    set_cell_borders,
    set_cell_margins,
    set_cell_shading,
    set_cell_width,
    set_row_min_height,
)


@dataclass(frozen=True, slots=True)
class ExtractedCellSpec:
    """Single table cell with styled runs, alignment, borders, shading, and interior images."""

    runs: tuple[StyledTextRun, ...]
    alignment: WD_ALIGN_PARAGRAPH
    bg_hex: str | None
    border_top: bool
    border_bottom: bool
    border_left: bool
    border_right: bool
    border_color_hex: str
    embedded_image_bboxes: tuple[tuple[float, float, float, float], ...] = ()


@dataclass(frozen=True, slots=True)
class TableMergeSpan:
    """Merged rectangular cell region in 0-based grid coordinates."""

    top_row: int
    left_col: int
    bottom_row: int
    right_col: int


@dataclass(frozen=True, slots=True)
class ExtractedTableSpec:
    """Complete reconstructed table ready for native Word insertion."""

    bbox: tuple[float, float, float, float]
    rows: tuple[tuple[ExtractedCellSpec, ...], ...]
    col_widths_pt: tuple[float, ...]
    row_heights_pt: tuple[float, ...]
    merges: tuple[TableMergeSpan, ...]
    has_visible_borders: bool


def _boxes_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    *,
    pad: float = 1.0,
) -> bool:
    return not (
        a[2] <= b[0] + pad
        or a[0] >= b[2] - pad
        or a[3] <= b[1] + pad
        or a[1] >= b[3] - pad
    )


def build_runs_from_chars(
    chars: list[dict[str, Any]],
    underline_segments: list[tuple[float, float, float]],
    hyperlink_boxes: list[tuple[tuple[float, float, float, float], str]],
    *,
    default_font_family: str = "Calibri",
) -> tuple[list[StyledTextRun], float, float, float]:
    """Convert ordered pdfplumber chars into StyledTextRuns with superscript/subscript detection."""
    if not chars:
        return ([], 0.0, 0.0, 11.0)

    sizes = [float(c.get("size", 11.0)) for c in chars if c.get("size")]
    avg_size = sum(sizes) / len(sizes) if sizes else 11.0
    modal_size = statistics.median(sizes) if sizes else 11.0
    tops = [float(c.get("top", 0.0)) for c in chars]
    single_line = (max(tops) - min(tops)) <= max(6.0, modal_size * 0.95)
    dom_center_y = (
        statistics.median(
            (
                float(c.get("top", 0.0))
                + float(c.get("bottom", float(c.get("top", 0.0)) + modal_size))
            )
            * 0.5
            for c in chars
            if float(c.get("size", modal_size) or modal_size) >= modal_size * 0.84
        )
        if single_line
        else None
    )

    if single_line:
        ordered = sorted(chars, key=lambda c: float(c.get("x0", 0.0)))
    else:
        # Group into visual lines by vertical proximity before sorting each line left-to-right
        # so slight baseline/superscript offsets never scramble character order.
        y_tol = max(3.5, modal_size * 0.45)
        y_sorted = sorted(chars, key=lambda c: float(c.get("top", 0.0)))
        line_groups: list[list[dict[str, Any]]] = []
        anchor_top: float | None = None
        for ch in y_sorted:
            ctop = float(ch.get("top", 0.0))
            if anchor_top is None or abs(ctop - anchor_top) > y_tol:
                line_groups.append([ch])
                anchor_top = ctop
            else:
                line_groups[-1].append(ch)
        ordered = [
            ch
            for grp in line_groups
            for ch in sorted(grp, key=lambda c: float(c.get("x0", 0.0)))
        ]

    has_explicit_spaces = any(str(c.get("text", "")) == " " for c in ordered)
    space_gap_thresh = (
        max(3.2, modal_size * 0.34) if has_explicit_spaces else max(2.2, modal_size * 0.26)
    )
    runs: list[StyledTextRun] = []

    current_chars: list[str] = []
    current_style: tuple[
        str, float, bool, bool, bool, ScriptMode, bool, tuple[int, int, int] | None, str | None
    ] | None = None
    prev_x1: float | None = None
    prev_top: float | None = None

    x0_min = min(float(c.get("x0", 0.0)) for c in ordered)
    x1_max = max(float(c.get("x1", 0.0)) for c in ordered)

    for ch in ordered:
        txt = str(ch.get("text", ""))
        cx0 = float(ch.get("x0", 0.0))
        cx1 = float(ch.get("x1", cx0))
        ctop = float(ch.get("top", 0.0))
        cbot = float(ch.get("bottom", ctop + avg_size))
        csize = float(ch.get("size", avg_size) or avg_size)
        gap_x = (cx0 - prev_x1) if prev_x1 is not None else 0.0

        if (
            not single_line
            and prev_top is not None
            and abs(ctop - prev_top) > max(4.5, modal_size * 0.72)
        ):
            current_chars.append("\n")
        elif (
            prev_x1 is not None
            and txt != " "
            and gap_x > space_gap_thresh
            and (not current_chars or current_chars[-1] not in {" ", "\n"})
            and not (txt in {",", ".", ";", ":", "!", "?", ")", "]"} and gap_x < modal_size * 0.42)
            and not (
                current_chars and current_chars[-1] in {"(", "["} and gap_x < modal_size * 0.42
            )
        ):
            current_chars.append(" ")

        font_meta = normalize_pdf_font(str(ch.get("fontname", "") or default_font_family))
        is_mono = is_monospace_font(font_meta.family)
        rgb = pdf_color_to_rgb(ch.get("non_stroking_color"))

        script_mode: ScriptMode = "normal"
        if dom_center_y is not None and txt.strip() and csize <= modal_size * 0.82:
            cy = (ctop + cbot) * 0.5
            if cy < dom_center_y - max(1.5, modal_size * 0.16):
                script_mode = "superscript"
            elif cy > dom_center_y + max(1.5, modal_size * 0.16):
                script_mode = "subscript"

        is_underlined = (
            any(
                abs(uy - cbot) <= 4.0 and ux0 <= cx0 + 2.0 and ux1 >= cx1 - 2.0
                for ux0, uy, ux1 in underline_segments
            )
            if underline_segments
            else False
        )

        uri: str | None = None
        if hyperlink_boxes:
            mid_x = (cx0 + cx1) * 0.5
            mid_y = (ctop + cbot) * 0.5
            for hbox, huri in hyperlink_boxes:
                if (
                    hbox[0] - 1.0 <= mid_x <= hbox[2] + 1.0
                    and hbox[1] - 1.0 <= mid_y <= hbox[3] + 1.0
                ):
                    uri = huri
                    break

        style_key: tuple[
            str, float, bool, bool, bool, ScriptMode, bool, tuple[int, int, int] | None, str | None
        ] = (
            font_meta.family,
            round(csize * 2.0) / 2.0,
            font_meta.bold,
            font_meta.italic,
            is_underlined or bool(uri),
            script_mode,
            is_mono,
            rgb,
            uri,
        )

        if current_style is not None and style_key != current_style and current_chars:
            runs.append(
                StyledTextRun(
                    text="".join(current_chars),
                    font_family=current_style[0],
                    font_size_pt=current_style[1],
                    bold=current_style[2],
                    italic=current_style[3],
                    underline=current_style[4],
                    script_mode=current_style[5],
                    is_monospace=current_style[6],
                    color_rgb=current_style[7],
                    hyperlink_uri=current_style[8],
                )
            )
            current_chars = []

        current_style = style_key
        current_chars.append(txt)
        prev_x1 = cx1
        prev_top = ctop

    if current_style is not None and current_chars:
        runs.append(
            StyledTextRun(
                text="".join(current_chars),
                font_family=current_style[0],
                font_size_pt=current_style[1],
                bold=current_style[2],
                italic=current_style[3],
                underline=current_style[4],
                script_mode=current_style[5],
                is_monospace=current_style[6],
                color_rgb=current_style[7],
                hyperlink_uri=current_style[8],
            )
        )

    return (runs, x0_min, x1_max, avg_size)


def _sample_cell_shading(
    cell_bbox: tuple[float, float, float, float],
    rects: list[dict[str, Any]],
    *,
    has_light_text: bool = False,
) -> str | None:
    cx = (cell_bbox[0] + cell_bbox[2]) * 0.5
    cy = (cell_bbox[1] + cell_bbox[3]) * 0.5
    cell_area = max((cell_bbox[2] - cell_bbox[0]) * (cell_bbox[3] - cell_bbox[1]), 1.0)

    best_fill: str | None = None
    best_area = 0.0
    for rect in rects:
        # Stroked-only outline rects carry fill=False; never treat as black fill
        if not rect.get("fill", False):
            continue
        rx0 = float(rect.get("x0", 0.0))
        ry0 = float(rect.get("top", 0.0))
        rx1 = float(rect.get("x1", 0.0))
        ry1 = float(rect.get("bottom", 0.0))
        if rx0 <= cx <= rx1 and ry0 <= cy <= ry1:
            overlap_w = max(0.0, min(cell_bbox[2], rx1) - max(cell_bbox[0], rx0))
            overlap_h = max(0.0, min(cell_bbox[3], ry1) - max(cell_bbox[1], ry0))
            area = overlap_w * overlap_h
            if area >= cell_area * 0.45:
                rgb = pdf_color_to_rgb(rect.get("non_stroking_color"))
                if rgb is not None and not is_near_white(rgb):
                    # Guard against dark fill painting dark/black text solid black-on-black
                    if is_dark_color(rgb) and not has_light_text:
                        continue
                    if area >= best_area:
                        best_area = area
                        best_fill = rgb_to_hex(rgb)
    return best_fill


def _check_border_presence(
    cell_bbox: tuple[float, float, float, float],
    lines: list[dict[str, Any]],
    rects: list[dict[str, Any]],
) -> tuple[bool, bool, bool, bool, str]:
    x0, top, x1, bottom = cell_bbox
    tol = 3.5
    b_top = b_bot = b_left = b_right = False
    color_hex = "D4D4D8"

    for ln in lines:
        lx0 = float(ln.get("x0", 0.0))
        lx1 = float(ln.get("x1", 0.0))
        ly0 = float(ln.get("top", 0.0))
        ly1 = float(ln.get("bottom", 0.0))
        rgb = pdf_color_to_rgb(ln.get("stroking_color"))

        if abs(ly0 - ly1) <= 3.0 and lx1 >= x0 + 2.0 and lx0 <= x1 - 2.0:
            if abs(ly0 - top) <= tol:
                b_top = True
                if rgb:
                    color_hex = rgb_to_hex(rgb)
            if abs(ly0 - bottom) <= tol:
                b_bot = True
                if rgb:
                    color_hex = rgb_to_hex(rgb)
        if abs(lx0 - lx1) <= 3.0 and ly1 >= top + 2.0 and ly0 <= bottom - 2.0:
            if abs(lx0 - x0) <= tol:
                b_left = True
            if abs(lx0 - x1) <= tol:
                b_right = True

    for rect in rects:
        if not rect.get("stroke", False) and rect.get("linewidth", 0) == 0:
            continue
        rx0 = float(rect.get("x0", 0.0))
        ry0 = float(rect.get("top", 0.0))
        rx1 = float(rect.get("x1", 0.0))
        ry1 = float(rect.get("bottom", 0.0))
        if abs(ry0 - top) <= tol and rx0 <= x0 + tol and rx1 >= x1 - tol:
            b_top = True
        if abs(ry1 - bottom) <= tol and rx0 <= x0 + tol and rx1 >= x1 - tol:
            b_bot = True
        if abs(rx0 - x0) <= tol and ry0 <= top + tol and ry1 >= bottom - tol:
            b_left = True
        if abs(rx1 - x1) <= tol and ry0 <= top + tol and ry1 >= bottom - tol:
            b_right = True

    return (b_top, b_bot, b_left, b_right, color_hex)


def _table_bisects_words(
    tbbox: tuple[float, float, float, float],
    page_words: list[dict[str, Any]],
) -> bool:
    """Return True if a candidate table edge slices horizontally through multi-char words."""
    tx0, ttop, tx1, tbot = tbbox
    sliced = 0
    for w in page_words:
        wy0 = float(w.get("top", 0.0))
        wy1 = float(w.get("bottom", 0.0))
        if wy1 < ttop + 1.0 or wy0 > tbot - 1.0:
            continue
        wx0 = float(w.get("x0", 0.0))
        wx1 = float(w.get("x1", 0.0))
        if wx1 - wx0 < 8.0:
            continue
        if (wx0 < tx0 - 3.0 < wx1 - 3.0) or (wx0 + 3.0 < tx1 < wx1 - 3.0):
            sliced += 1
            if sliced >= 2:
                return True
    return False


def _table_from_pdfplumber(
    plumber_table: Any,
    *,
    page_area: float,
    page_words: list[dict[str, Any]],
    page_images: list[dict[str, Any]],
    page_chars: list[dict[str, Any]],
    page_rects: list[dict[str, Any]],
    page_lines: list[dict[str, Any]],
    underline_segments: list[tuple[float, float, float]],
    hyperlink_boxes: list[tuple[tuple[float, float, float, float], str]],
    is_ruled: bool,
) -> ExtractedTableSpec | None:
    bbox = tuple(float(v) for v in plumber_table.bbox)
    raw_rows = plumber_table.extract() or []
    if not raw_rows:
        return None
    if not is_ruled and _table_bisects_words(bbox, page_words):
        return None

    # Build exact column x boundaries & row y boundaries from pdfplumber table geometry
    col_bounds_set: set[float] = {bbox[0], bbox[2]}
    row_bounds_set: set[float] = {bbox[1], bbox[3]}
    cells_list = list(getattr(plumber_table, "cells", []) or [])
    for cell_box in cells_list:
        if cell_box is None:
            continue
        col_bounds_set.add(round(float(cell_box[0]), 2))
        col_bounds_set.add(round(float(cell_box[2]), 2))
        row_bounds_set.add(round(float(cell_box[1]), 2))
        row_bounds_set.add(round(float(cell_box[3]), 2))

    # Fallback evenly distributed grid bounds if cells are sparse
    col_xs = sorted(col_bounds_set)
    row_ys = sorted(row_bounds_set)
    if len(col_xs) < 2 or len(row_ys) < 2:
        return None

    # Merge nearly identical grid boundaries (< 2pt)
    def _dedupe(vals: list[float]) -> list[float]:
        out: list[float] = [vals[0]]
        for v in vals[1:]:
            if v - out[-1] >= 2.5:
                out.append(v)
        return out

    col_xs = _dedupe(col_xs)
    row_ys = _dedupe(row_ys)
    num_cols = len(col_xs) - 1
    num_rows = len(row_ys) - 1
    if num_cols <= 0 or num_rows <= 0:
        return None

    # Reject 1-column diagram boxes and page-frame wrapper boxes that enclose images
    table_area = max((bbox[2] - bbox[0]) * (bbox[3] - bbox[1]), 0.0)
    area_ratio = table_area / max(page_area, 1.0)
    if num_cols <= 1:
        return None

    has_enclosed_image = any(
        _boxes_overlap(
            bbox,
            (
                float(im.get("x0", 0.0)),
                float(im.get("top", 0.0)),
                float(im.get("x1", 0.0)),
                float(im.get("bottom", 0.0)),
            ),
            pad=4.0,
        )
        and (float(im.get("x1", 0.0)) - float(im.get("x0", 0.0))) >= 24.0
        for im in page_images
    )
    if area_ratio >= 0.65 and has_enclosed_image:
        return None

    total_cells = num_cols * num_rows
    non_empty_texts = [
        str(val or "").strip() for row in raw_rows for val in row if str(val or "").strip()
    ]
    fill_ratio = len(non_empty_texts) / max(total_cells, 1)
    if (not is_ruled or num_cols >= 4) and fill_ratio < 0.34:
        return None

    # Reject sparse borderless grids that fragment regular prose or slide bullets
    if not is_ruled:
        if num_cols < 2 or num_rows < 3:
            return None
        if len(non_empty_texts) < num_cols * 2:
            return None
        if num_rows >= 10 and num_cols >= 4 and fill_ratio < 0.55:
            return None
        avg_words = sum(len(t.split()) for t in non_empty_texts) / max(len(non_empty_texts), 1)
        if area_ratio >= 0.50 and avg_words > 6.0:
            return None

    col_widths = tuple(max(14.0, col_xs[i + 1] - col_xs[i]) for i in range(num_cols))
    row_heights = tuple(max(14.0, row_ys[i + 1] - row_ys[i]) for i in range(num_rows))

    # Index characters inside table bbox once for O(cells + table_chars) lookup
    table_chars = [
        ch
        for ch in page_chars
        if bbox[0] - 2.0 <= float(ch.get("x0", 0.0)) <= bbox[2] + 2.0
        and bbox[1] - 2.0 <= float(ch.get("top", 0.0)) <= bbox[3] + 2.0
    ]

    # Map merged cell regions from pdfplumber cells geometry
    merges: list[TableMergeSpan] = []
    covered: set[tuple[int, int]] = set()
    cell_spans_by_tl: dict[tuple[int, int], tuple[float, float, float, float]] = {}

    def _find_index(bounds: list[float], val: float) -> int:
        best_idx = 0
        best_diff = abs(bounds[0] - val)
        for i, b in enumerate(bounds):
            diff = abs(b - val)
            if diff < best_diff:
                best_diff = diff
                best_idx = i
        return best_idx

    for cell_box in cells_list:
        if cell_box is None:
            continue
        cx0, ctop, cx1, cbot = (float(v) for v in cell_box)
        c_start = min(num_cols - 1, _find_index(col_xs, cx0))
        c_end = max(c_start, min(num_cols - 1, _find_index(col_xs, cx1) - 1))
        r_start = min(num_rows - 1, _find_index(row_ys, ctop))
        r_end = max(r_start, min(num_rows - 1, _find_index(row_ys, cbot) - 1))
        cell_spans_by_tl[(r_start, c_start)] = (cx0, ctop, cx1, cbot)
        if r_end > r_start or c_end > c_start:
            merges.append(TableMergeSpan(r_start, c_start, r_end, c_end))
        for rr in range(r_start, r_end + 1):
            for cc in range(c_start, c_end + 1):
                covered.add((rr, cc))

    grid_rows: list[tuple[ExtractedCellSpec, ...]] = []
    any_visible_border = False

    for r in range(num_rows):
        row_cells: list[ExtractedCellSpec] = []
        for c in range(num_cols):
            cell_box = cell_spans_by_tl.get(
                (r, c),
                (col_xs[c], row_ys[r], col_xs[c + 1], row_ys[r + 1]),
            )
            cx0, ctop, cx1, cbot = cell_box
            c_chars = [
                ch
                for ch in table_chars
                if (float(ch.get("x0", 0.0)) + float(ch.get("x1", 0.0))) * 0.5 >= cx0 - 1.0
                and (float(ch.get("x0", 0.0)) + float(ch.get("x1", 0.0))) * 0.5 <= cx1 + 1.0
                and (float(ch.get("top", 0.0)) + float(ch.get("bottom", 0.0))) * 0.5 >= ctop - 1.0
                and (float(ch.get("top", 0.0)) + float(ch.get("bottom", 0.0))) * 0.5 <= cbot + 1.0
            ]
            runs, tx0, tx1, _ = build_runs_from_chars(
                c_chars, underline_segments, hyperlink_boxes
            )
            if not runs and r < len(raw_rows) and c < len(raw_rows[r]):
                fallback_txt = str(raw_rows[r][c] or "").strip()
                if fallback_txt:
                    runs = [
                        StyledTextRun(
                            text=fallback_txt,
                            font_family="Calibri",
                            font_size_pt=10.0,
                            bold=(r == 0),
                        )
                    ]

            align = (
                infer_paragraph_alignment(tx0, tx1, cx0 + 2.0, cx1 - 2.0)
                if runs and tx1 > tx0
                else WD_ALIGN_PARAGRAPH.LEFT
            )
            has_light_text = any(
                r.text.strip() and rgb_luminance(r.color_rgb) >= 0.55 for r in runs
            )
            bg_hex = _sample_cell_shading(
                cell_box,
                page_rects,
                has_light_text=has_light_text,
            )
            b_top, b_bot, b_left, b_right, border_color = _check_border_presence(
                cell_box, page_lines, page_rects
            )
            if is_ruled and not (b_top or b_bot or b_left or b_right):
                b_top = b_bot = b_left = b_right = True
            if b_top or b_bot or b_left or b_right:
                any_visible_border = True

            cell_imgs: list[tuple[float, float, float, float]] = []
            for im in page_images:
                ix0 = float(im.get("x0", 0.0))
                itop = float(im.get("top", 0.0))
                ix1 = float(im.get("x1", 0.0))
                ibot = float(im.get("bottom", 0.0))
                iw = ix1 - ix0
                ih = ibot - itop
                imx = (ix0 + ix1) * 0.5
                imy = (itop + ibot) * 0.5
                if (
                    12.0 <= iw <= (cx1 - cx0) + 14.0
                    and 12.0 <= ih <= (cbot - ctop) + 14.0
                    and cx0 - 3.0 <= imx <= cx1 + 3.0
                    and ctop - 3.0 <= imy <= cbot + 3.0
                ):
                    cell_imgs.append((ix0, itop, ix1, ibot))

            row_cells.append(
                ExtractedCellSpec(
                    runs=tuple(runs),
                    alignment=align,
                    bg_hex=bg_hex,
                    border_top=b_top,
                    border_bottom=b_bot,
                    border_left=b_left,
                    border_right=b_right,
                    border_color_hex=border_color,
                    embedded_image_bboxes=tuple(cell_imgs),
                )
            )
        grid_rows.append(tuple(row_cells))

    return ExtractedTableSpec(
        bbox=bbox,
        rows=tuple(grid_rows),
        col_widths_pt=col_widths,
        row_heights_pt=row_heights,
        merges=tuple(merges),
        has_visible_borders=any_visible_border,
    )


def _extract_horizontal_rule_tables(
    page: pdfplumber.page.Page,
    *,
    page_chars: list[dict[str, Any]],
    page_rects: list[dict[str, Any]],
    page_lines: list[dict[str, Any]],
    page_words: list[dict[str, Any]],
    underline_segments: list[tuple[float, float, float]],
    hyperlink_boxes: list[tuple[tuple[float, float, float, float], str]],
    existing_boxes: list[tuple[float, float, float, float]],
) -> list[ExtractedTableSpec]:
    """Reconstruct modern borderless-vertical tables framed by H-divider lines & shaded rows."""
    page_w = float(page.width)
    h_rules: list[tuple[float, float, float]] = []
    for ln in page_lines:
        ly0 = float(ln.get("top", 0.0))
        ly1 = float(ln.get("bottom", 0.0))
        lx0 = float(ln.get("x0", 0.0))
        lx1 = float(ln.get("x1", 0.0))
        if abs(ly1 - ly0) <= 2.5 and (lx1 - lx0) >= page_w * 0.40:
            h_rules.append(((ly0 + ly1) * 0.5, lx0, lx1))

    if len(h_rules) < 3:
        return []

    h_rules.sort(key=lambda r: r[0])
    # Deduplicate horizontal rules within 2.5pt vertical proximity
    dedup_rules: list[tuple[float, float, float]] = [h_rules[0]]
    for y, x0, x1 in h_rules[1:]:
        if abs(y - dedup_rules[-1][0]) >= 2.5:
            dedup_rules.append((y, x0, x1))

    # Group contiguous H-rules sharing matching X-range and moderate row spacing (<= 36pt)
    groups: list[list[tuple[float, float, float]]] = []
    cur: list[tuple[float, float, float]] = [dedup_rules[0]]
    for r in dedup_rules[1:]:
        if (
            abs(r[1] - cur[-1][1]) <= 24.0
            and abs(r[2] - cur[-1][2]) <= 24.0
            and 8.0 <= (r[0] - cur[-1][0]) <= 36.0
        ):
            cur.append(r)
        else:
            if len(cur) >= 3:
                groups.append(cur)
            cur = [r]
    if len(cur) >= 3:
        groups.append(cur)

    results: list[ExtractedTableSpec] = []
    for grp in groups:
        gx0 = min(r[1] for r in grp)
        gx1 = max(r[2] for r in grp)
        # Include header row above first rule when present inside shaded/header band
        first_y = grp[0][0]
        last_y = grp[-1][0]
        header_top = first_y
        for rect in page_rects:
            if not rect.get("fill", False):
                continue
            ry0 = float(rect.get("top", 0.0))
            ry1 = float(rect.get("bottom", 0.0))
            rx0 = float(rect.get("x0", 0.0))
            rx1 = float(rect.get("x1", 0.0))
            if (
                abs(ry1 - first_y) <= 4.0
                and 10.0 <= (ry1 - ry0) <= 28.0
                and rx0 <= gx0 + 10.0
                and rx1 >= gx1 - 10.0
            ):
                header_top = ry0
                break
        if header_top == first_y:
            # Check for unshaded header words within 18pt immediately above top rule
            above_words = [
                w for w in page_words
                if (first_y - 20.0) <= float(w["top"]) < first_y - 2.0
                and float(w["x0"]) >= gx0 - 6.0 and float(w["x1"]) <= gx1 + 6.0
            ]
            if len(above_words) >= 2:
                header_top = min(float(w["top"]) for w in above_words) - 2.0

        row_ys = ([header_top] if header_top < first_y - 4.0 else []) + [r[0] for r in grp]
        tbbox = (gx0, row_ys[0], gx1, last_y)
        if any(_boxes_overlap(tbbox, ex) for ex in existing_boxes):
            continue

        # Infer consistent X columns from multi-word gaps across rows inside table bounds
        t_words = [
            w for w in page_words
            if float(w["x0"]) >= gx0 - 6.0 and float(w["x1"]) <= gx1 + 6.0
            and float(w["top"]) >= row_ys[0] - 2.0 and float(w["bottom"]) <= last_y + 2.0
        ]
        if len(t_words) < 4:
            continue

        # Merge horizontally touching words into phrase spans per row band
        phrase_spans: list[tuple[float, float]] = []
        for r_i in range(len(row_ys) - 1):
            ry0, ry1 = row_ys[r_i], row_ys[r_i + 1]
            r_words = sorted(
                (
                    w
                    for w in t_words
                    if ry0 - 1.5 <= (float(w["top"]) + float(w["bottom"])) * 0.5 <= ry1 + 1.5
                ),
                key=lambda w: float(w["x0"]),
            )
            if not r_words:
                continue
            sx0, sx1 = float(r_words[0]["x0"]), float(r_words[0]["x1"])
            for w in r_words[1:]:
                wx0, wx1 = float(w["x0"]), float(w["x1"])
                if wx0 - sx1 <= 12.0:
                    sx1 = max(sx1, wx1)
                else:
                    phrase_spans.append((sx0, sx1))
                    sx0, sx1 = wx0, wx1
            phrase_spans.append((sx0, sx1))

        if not phrase_spans:
            continue
        phrase_spans.sort(key=lambda s: s[0])
        col_clusters: list[list[float]] = [[phrase_spans[0][0], phrase_spans[0][1]]]
        for sx0, sx1 in phrase_spans[1:]:
            if sx0 <= col_clusters[-1][1] + 6.0:
                col_clusters[-1][1] = max(col_clusters[-1][1], sx1)
            else:
                col_clusters.append([sx0, sx1])

        if len(col_clusters) < 2 or len(col_clusters) > 10:
            continue

        col_bounds: list[float] = [gx0]
        for ci in range(len(col_clusters) - 1):
            col_bounds.append((col_clusters[ci][1] + col_clusters[ci + 1][0]) * 0.5)
        col_bounds.append(gx1)

        col_widths = tuple(
            max(24.0, col_bounds[i + 1] - col_bounds[i]) for i in range(len(col_bounds) - 1)
        )
        row_heights = tuple(
            max(12.0, row_ys[i + 1] - row_ys[i]) for i in range(len(row_ys) - 1)
        )

        table_chars = [
            ch for ch in page_chars
            if gx0 - 3.0 <= float(ch.get("x0", 0.0)) <= gx1 + 3.0
            and row_ys[0] - 3.0 <= float(ch.get("top", 0.0)) <= last_y + 3.0
        ]

        grid_rows: list[tuple[ExtractedCellSpec, ...]] = []
        for r_idx in range(len(row_ys) - 1):
            ry0, ry1 = row_ys[r_idx], row_ys[r_idx + 1]
            row_cells: list[ExtractedCellSpec] = []
            for c_idx in range(len(col_bounds) - 1):
                cx0, cx1 = col_bounds[c_idx], col_bounds[c_idx + 1]
                cell_box = (cx0, ry0, cx1, ry1)
                c_chars = [
                    ch
                    for ch in table_chars
                    if cx0 - 2.0
                    <= (float(ch.get("x0", 0.0)) + float(ch.get("x1", 0.0))) * 0.5
                    <= cx1 + 2.0
                    and ry0 - 2.0
                    <= (float(ch.get("top", 0.0)) + float(ch.get("bottom", 0.0))) * 0.5
                    <= ry1 + 2.0
                ]
                runs, tx0, tx1, _ = build_runs_from_chars(
                    c_chars, underline_segments, hyperlink_boxes
                )
                align = (
                    infer_paragraph_alignment(tx0, tx1, cx0 + 2.0, cx1 - 2.0)
                    if runs and tx1 > tx0
                    else WD_ALIGN_PARAGRAPH.LEFT
                )
                has_light_text = any(
                    r.text.strip() and rgb_luminance(r.color_rgb) >= 0.55 for r in runs
                )
                bg_hex = _sample_cell_shading(
                    cell_box, page_rects, has_light_text=has_light_text
                )
                row_cells.append(
                    ExtractedCellSpec(
                        runs=tuple(runs),
                        alignment=align,
                        bg_hex=bg_hex,
                        border_top=(r_idx == 0),
                        border_bottom=True,
                        border_left=False,
                        border_right=False,
                        border_color_hex="CBD5E1",
                    )
                )
            grid_rows.append(tuple(row_cells))

        results.append(
            ExtractedTableSpec(
                bbox=tbbox,
                rows=tuple(grid_rows),
                col_widths_pt=col_widths,
                row_heights_pt=row_heights,
                merges=(),
                has_visible_borders=True,
            )
        )
    return results


def extract_page_tables(
    page: pdfplumber.page.Page,
    *,
    underline_segments: list[tuple[float, float, float]],
    hyperlink_boxes: list[tuple[tuple[float, float, float, float], str]],
    allow_borderless: bool = True,
) -> list[ExtractedTableSpec]:
    """Extract ruled, horizontal-rule, and validated borderless tables safely."""
    page_chars = page.chars or []
    page_rects = page.rects or []
    page_lines = page.lines or []
    page_images = page.images or []
    page_words = page.extract_words() or []
    page_area = max(float(page.width) * float(page.height), 1.0)

    extracted: list[ExtractedTableSpec] = []

    ruled_tables = page.find_tables(
        table_settings={
            "vertical_strategy": "lines",
            "horizontal_strategy": "lines",
            "snap_tolerance": 4,
            "join_tolerance": 4,
            "intersection_tolerance": 4,
        }
    ) or []

    for tbl in ruled_tables:
        spec = _table_from_pdfplumber(
            tbl,
            page_area=page_area,
            page_words=page_words,
            page_images=page_images,
            page_chars=page_chars,
            page_rects=page_rects,
            page_lines=page_lines,
            underline_segments=underline_segments,
            hyperlink_boxes=hyperlink_boxes,
            is_ruled=True,
        )
        if spec is not None:
            extracted.append(spec)

    if not extracted:
        extracted.extend(
            _extract_horizontal_rule_tables(
                page,
                page_chars=page_chars,
                page_rects=page_rects,
                page_lines=page_lines,
                page_words=page_words,
                underline_segments=underline_segments,
                hyperlink_boxes=hyperlink_boxes,
                existing_boxes=[e.bbox for e in extracted],
            )
        )

    # Check text-aligned borderless tables only when no ruled/H-rule table exists and not a slide
    if not extracted and allow_borderless:
        text_tables = page.find_tables(
            table_settings={
                "vertical_strategy": "text",
                "horizontal_strategy": "text",
                "min_words_vertical": 3,
                "min_words_horizontal": 2,
                "text_x_tolerance": 4,
                "text_y_tolerance": 4,
            }
        ) or []
        for tbl in text_tables:
            tbbox = tuple(float(v) for v in tbl.bbox)
            if any(_boxes_overlap(tbbox, existing.bbox) for existing in extracted):
                continue
            spec = _table_from_pdfplumber(
                tbl,
                page_area=page_area,
                page_words=page_words,
                page_images=page_images,
                page_chars=page_chars,
                page_rects=page_rects,
                page_lines=page_lines,
                underline_segments=underline_segments,
                hyperlink_boxes=hyperlink_boxes,
                is_ruled=False,
            )
            if spec is not None:
                extracted.append(spec)

    extracted.sort(key=lambda item: (item.bbox[1], item.bbox[0]))
    return extracted


def extract_table_from_ocr_lines(
    ocr_lines: list[OcrLine],
    page_w_pt: float,
) -> tuple[list[ExtractedTableSpec], set[int]]:
    """Detect structured multi-column tabular rows in scanned OCR spans."""
    if len(ocr_lines) < 6:
        return ([], set())

    # Group spans into horizontal row bands
    row_bands: list[list[tuple[int, OcrLine]]] = []
    for idx, span in enumerate(ocr_lines):
        if row_bands and abs(span.y_min - row_bands[-1][0][1].y_min) <= 8.0:
            row_bands[-1].append((idx, span))
        else:
            row_bands.append([(idx, span)])

    # Find contiguous runs of rows containing >= 2 clearly separated horizontal cells
    tables: list[ExtractedTableSpec] = []
    consumed_indices: set[int] = set()

    i = 0
    while i < len(row_bands):
        band = sorted(row_bands[i], key=lambda pair: pair[1].x_min)
        if len(band) < 2:
            i += 1
            continue

        # Check horizontal gap >= 22pt between spans in the band
        has_wide_gap = any(
            band[k + 1][1].x_min - band[k][1].x_max >= 22.0 for k in range(len(band) - 1)
        )
        if not has_wide_gap:
            i += 1
            continue

        run_end = i + 1
        while run_end < len(row_bands):
            nxt = sorted(row_bands[run_end], key=lambda pair: pair[1].x_min)
            if len(nxt) >= 2 and any(
                nxt[k + 1][1].x_min - nxt[k][1].x_max >= 18.0 for k in range(len(nxt) - 1)
            ):
                run_end += 1
            else:
                break

        if run_end - i >= 3:
            selected_bands = row_bands[i:run_end]
            col_starts: list[float] = []
            for b in selected_bands:
                for _, sp in b:
                    if not any(abs(sp.x_min - cx) <= 28.0 for cx in col_starts):
                        col_starts.append(sp.x_min)
            col_starts.sort()
            if 2 <= len(col_starts) <= 8:
                n_cols = len(col_starts)
                x0 = min(sp.x_min for b in selected_bands for _, sp in b)
                y0 = min(sp.y_min for b in selected_bands for _, sp in b)
                x1 = max(sp.x_max for b in selected_bands for _, sp in b)
                y1 = max(sp.y_max for b in selected_bands for _, sp in b)

                grid_rows: list[tuple[ExtractedCellSpec, ...]] = []
                for r_idx, b in enumerate(selected_bands):
                    buckets: list[list[str]] = [[] for _ in range(n_cols)]
                    for idx_val, sp in b:
                        consumed_indices.add(idx_val)
                        best_c = min(range(n_cols), key=lambda c: abs(col_starts[c] - sp.x_min))
                        buckets[best_c].append(sp.text)
                    row_cells = tuple(
                        ExtractedCellSpec(
                            runs=(
                                StyledTextRun(
                                    text=" ".join(buckets[c]),
                                    font_family="Calibri",
                                    font_size_pt=10.0,
                                    bold=(r_idx == 0),
                                ),
                            )
                            if buckets[c]
                            else (),
                            alignment=WD_ALIGN_PARAGRAPH.LEFT,
                            bg_hex="F4F4F5" if r_idx == 0 else None,
                            border_top=True,
                            border_bottom=True,
                            border_left=True,
                            border_right=True,
                            border_color_hex="D4D4D8",
                        )
                        for c in range(n_cols)
                    )
                    grid_rows.append(row_cells)

                col_w = max(48.0, (x1 - x0) / n_cols)
                tables.append(
                    ExtractedTableSpec(
                        bbox=(x0, y0, x1, y1),
                        rows=tuple(grid_rows),
                        col_widths_pt=tuple(col_w for _ in range(n_cols)),
                        row_heights_pt=tuple(20.0 for _ in grid_rows),
                        merges=(),
                        has_visible_borders=True,
                    )
                )
        i = run_end

    return (tables, consumed_indices)


def _crop_cell_image(
    pdfium_page: Any,
    bbox: tuple[float, float, float, float],
    page_w: float,
    page_h: float,
    scratch_dir: Path,
    seq: int,
) -> Path | None:
    """Render a small image situated inside a PDF table cell onto an opaque white PNG."""
    try:
        full_bm = pdfium_page.render(scale=200.0 / 72.0, rotation=0)
        pil_full = full_bm.to_pil()
        try:
            rgba = pil_full.convert("RGBA")
            canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            canvas.alpha_composite(rgba)
            pw, ph = canvas.size
            x0, top, x1, bot = bbox
            px0 = max(0, min(pw - 1, int(round((x0 / max(page_w, 1.0)) * pw))))
            py0 = max(0, min(ph - 1, int(round((top / max(page_h, 1.0)) * ph))))
            px1 = max(px0 + 4, min(pw, int(round((x1 / max(page_w, 1.0)) * pw))))
            py1 = max(py0 + 4, min(ph, int(round((bot / max(page_h, 1.0)) * ph))))
            crop = canvas.crop((px0, py0, px1, py1)).convert("RGB")
            out_path = scratch_dir / f"tbl_cell_img_{seq}.png"
            crop.save(out_path, format="PNG", optimize=True)
            return out_path
        finally:
            pil_full.close()
    except Exception:
        return None


def render_table_into_docx(
    doc: docx.Document,
    spec: ExtractedTableSpec,
    *,
    max_content_width_pt: float,
    page_break_before: bool = False,
    pdfium_page: Any = None,
    page_size_pt: tuple[float, float] | None = None,
    scratch_dir: Path | None = None,
    compact_scale: float = 1.0,
    seq_start: int = 0,
) -> int:
    """Insert an editable Word table with widths, shading, borders, merges, and cell images."""
    n_rows = len(spec.rows)
    n_cols = len(spec.col_widths_pt)
    if n_rows <= 0 or n_cols <= 0:
        return 0

    tbl = doc.add_table(rows=n_rows, cols=n_cols)
    tbl.alignment = WD_TABLE_ALIGNMENT.LEFT
    tbl.autofit = False

    total_src_w = max(sum(spec.col_widths_pt), 1.0)
    scale = min(1.0, max_content_width_pt / total_src_w)
    scaled_widths = [max(22.0, w * scale) for w in spec.col_widths_pt]
    pad_v = 14 if compact_scale >= 0.95 else 6
    line_ratio = 1.0 if compact_scale >= 0.95 else max(0.86, compact_scale ** 0.35)
    embedded_count = 0

    for r_idx, row_cells in enumerate(spec.rows):
        row = tbl.rows[r_idx]
        if r_idx < len(spec.row_heights_pt):
            set_row_min_height(row, max(10.0, spec.row_heights_pt[r_idx] * min(1.0, compact_scale)))
        for c_idx, cell_spec in enumerate(row_cells):
            cell = tbl.cell(r_idx, c_idx)
            set_cell_width(cell, scaled_widths[c_idx])
            set_cell_margins(cell, top_dxa=pad_v, bottom_dxa=pad_v, left_dxa=44, right_dxa=44)
            set_cell_borders(
                cell,
                top=cell_spec.border_top,
                bottom=cell_spec.border_bottom,
                left=cell_spec.border_left,
                right=cell_spec.border_right,
                color_hex=cell_spec.border_color_hex,
            )
            if cell_spec.bg_hex:
                set_cell_shading(cell, cell_spec.bg_hex)

            para = cell.paragraphs[0]
            if page_break_before and r_idx == 0 and c_idx == 0:
                para.paragraph_format.page_break_before = True
            para.alignment = cell_spec.alignment
            para.paragraph_format.space_before = Pt(0.5 if compact_scale >= 0.95 else 0.0)
            para.paragraph_format.space_after = Pt(0.5 if compact_scale >= 0.95 else 0.0)
            para.paragraph_format.line_spacing = line_ratio
            cell_dark_bg = False
            if cell_spec.bg_hex and len(cell_spec.bg_hex) == 6:
                try:
                    bg_rgb = (
                        int(cell_spec.bg_hex[0:2], 16),
                        int(cell_spec.bg_hex[2:4], 16),
                        int(cell_spec.bg_hex[4:6], 16),
                    )
                    cell_dark_bg = is_dark_color(bg_rgb)
                except ValueError:
                    cell_dark_bg = False
            if cell_spec.runs:
                eff_runs = (
                    list(cell_spec.runs)
                    if compact_scale >= 0.95
                    else [
                        StyledTextRun(
                            text=r.text,
                            font_family=r.font_family,
                            font_size_pt=max(6.5, r.font_size_pt * max(0.86, compact_scale ** 0.4)),
                            bold=r.bold,
                            italic=r.italic,
                            underline=r.underline,
                            color_rgb=r.color_rgb,
                            highlight_rgb=r.highlight_rgb,
                            hyperlink_uri=r.hyperlink_uri,
                            script_mode=r.script_mode,
                            is_monospace=r.is_monospace,
                        )
                        for r in cell_spec.runs
                    ]
                )
                append_styled_runs(para, eff_runs, has_dark_bg=cell_dark_bg)

            if (
                cell_spec.embedded_image_bboxes
                and pdfium_page is not None
                and scratch_dir is not None
                and page_size_pt is not None
            ):
                for img_box in cell_spec.embedded_image_bboxes:
                    img_p = _crop_cell_image(
                        pdfium_page,
                        img_box,
                        page_size_pt[0],
                        page_size_pt[1],
                        scratch_dir,
                        seq_start + embedded_count,
                    )
                    if img_p is None:
                        continue
                    embedded_count += 1
                    iw = max(12.0, img_box[2] - img_box[0])
                    ih = max(10.0, img_box[3] - img_box[1])
                    target_w = min(iw, max(16.0, scaled_widths[c_idx] - 6.0))
                    max_row_h = (
                        spec.row_heights_pt[r_idx] * min(1.0, compact_scale)
                        if r_idx < len(spec.row_heights_pt)
                        else 40.0
                    )
                    aspect = ih / max(iw, 1.0)
                    if target_w * aspect > max(14.0, max_row_h):
                        target_w = max(12.0, max(14.0, max_row_h) / max(aspect, 0.1))
                    para.add_run().add_picture(str(img_p), width=Pt(target_w))

    for m in spec.merges:
        if (
            0 <= m.top_row <= m.bottom_row < n_rows
            and 0 <= m.left_col <= m.right_col < n_cols
        ):
            top_left = tbl.cell(m.top_row, m.left_col)
            bot_right = tbl.cell(m.bottom_row, m.right_col)
            if top_left._tc is not bot_right._tc:
                top_left.merge(bot_right)
    return embedded_count
