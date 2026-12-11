"""Intelligent page-by-page PDF -> PPTX reconstruction engine."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pdfplumber
import pikepdf
import pptx
import pypdfium2 as pdfium
from docx.enum.text import WD_ALIGN_PARAGRAPH
from lxml import etree
from PIL import Image
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Pt

from convera_engine.converters.ocr_helper import OcrLine, ocr_pdf_page_with_geometry
from convera_engine.converters.pdf_docx.images import ExtractedGraphic, extract_page_graphics
from convera_engine.converters.pdf_docx.inspector import PageProfile, inspect_pdf_document
from convera_engine.converters.pdf_docx.layout_builder import (
    _char_center_in_any_box,
    _extract_hyperlink_boxes,
    _extract_underline_segments,
)
from convera_engine.converters.pdf_docx.styling import (
    StyledTextRun,
    infer_paragraph_alignment,
    is_dark_color,
    is_near_white,
    pdf_color_to_rgb,
    rgb_luminance,
    sanitize_xml_text,
)
from convera_engine.converters.pdf_docx.tables import (
    ExtractedTableSpec,
    build_runs_from_chars,
    extract_page_tables,
    extract_table_from_ocr_lines,
)
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext

ALIGN_TO_PPT: dict[WD_ALIGN_PARAGRAPH, PP_ALIGN] = {
    WD_ALIGN_PARAGRAPH.LEFT: PP_ALIGN.LEFT,
    WD_ALIGN_PARAGRAPH.CENTER: PP_ALIGN.CENTER,
    WD_ALIGN_PARAGRAPH.RIGHT: PP_ALIGN.RIGHT,
    WD_ALIGN_PARAGRAPH.JUSTIFY: PP_ALIGN.JUSTIFY,
}

_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"


@dataclass(frozen=True, slots=True)
class _BgShapeSpec:
    x0: float
    top: float
    x1: float
    bottom: float
    fill_rgb: tuple[int, int, int] | None
    stroke_rgb: tuple[int, int, int] | None
    stroke_width_pt: float


@dataclass(frozen=True, slots=True)
class _LineSeg:
    x0: float
    top: float
    x1: float
    bottom: float
    avg_size_pt: float
    runs: tuple[StyledTextRun, ...]
    alignment: PP_ALIGN
    bg_rgb: tuple[int, int, int] | None


@dataclass(frozen=True, slots=True)
class _TextBlock:
    x0: float
    top: float
    x1: float
    bottom: float
    lines: tuple[_LineSeg, ...]


def _boxes_overlap(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    *,
    pad: float = 1.5,
) -> bool:
    return not (
        a[2] <= b[0] + pad
        or a[0] >= b[2] - pad
        or a[3] <= b[1] + pad
        or a[1] >= b[3] - pad
    )


def _clamp_slide_pt(val: float) -> float:
    return max(72.0, min(4032.0, val))


def _save_pil_png(pil_img: Image.Image, out_path: Path) -> None:
    try:
        pil_img.save(out_path, format="PNG", compress_level=1)
    finally:
        pil_img.close()


def _render_pdfium_page_rgb(
    pdfium_doc: pdfium.PdfDocument,
    page_index: int,
    *,
    dpi: float = 180.0,
) -> Image.Image:
    page = pdfium_doc[page_index]
    try:
        scale = dpi / 72.0
        try:
            bmp = page.render(scale=scale, fill_color=(255, 255, 255, 255))
        except TypeError:
            bmp = page.render(scale=scale)
        try:
            raw_pil = bmp.to_pil()
            if raw_pil.mode in ("RGBA", "LA") or "transparency" in raw_pil.info:
                rgba = raw_pil.convert("RGBA")
                canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                return Image.alpha_composite(canvas, rgba).convert("RGB")
            return raw_pil.convert("RGB")
        finally:
            bmp.close()
    finally:
        page.close()


def _extract_chart_crop_boxes(
    page: pdfplumber.page.Page,
    *,
    excluded_boxes: list[tuple[float, float, float, float]],
) -> list[tuple[float, float, float, float]]:
    """Detect clustered vector bar/column chart regions not already handled as tables/diagrams."""
    page_w = float(page.width)
    page_h = float(page.height)
    rects = page.rects or []

    bar_candidates: list[tuple[float, float, float, float]] = []
    for r in rects:
        if not r.get("fill", False):
            continue
        rgb = pdf_color_to_rgb(r.get("non_stroking_color"))
        if rgb is None or is_near_white(rgb):
            continue
        x0 = float(r.get("x0", 0.0))
        top = float(r.get("top", 0.0))
        x1 = float(r.get("x1", 0.0))
        bot = float(r.get("bottom", 0.0))
        rw = x1 - x0
        rh = bot - top
        # Individual chart bars / legend swatches (smaller than slide banners)
        if rw < 6.0 or rh < 6.0 or rw > page_w * 0.35 or rh > page_h * 0.55:
            continue
        if any(_boxes_overlap((x0, top, x1, bot), eb, pad=2.0) for eb in excluded_boxes):
            continue
        bar_candidates.append((x0, top, x1, bot))

    if len(bar_candidates) < 3:
        return []

    clusters: list[tuple[list[float], int]] = []
    for x0, top, x1, bot in sorted(bar_candidates, key=lambda b: (b[1], b[0])):
        merged = False
        for i, (cl, cnt) in enumerate(clusters):
            if not (
                x1 < cl[0] - 42.0
                or x0 > cl[2] + 42.0
                or bot < cl[1] - 42.0
                or top > cl[3] + 42.0
            ):
                cl[0] = min(cl[0], x0)
                cl[1] = min(cl[1], top)
                cl[2] = max(cl[2], x1)
                cl[3] = max(cl[3], bot)
                clusters[i] = (cl, cnt + 1)
                merged = True
                break
        if not merged:
            clusters.append(([x0, top, x1, bot], 1))

    words = page.extract_words() or []
    result: list[tuple[float, float, float, float]] = []
    for cl, cnt in clusters:
        cw = cl[2] - cl[0]
        ch = cl[3] - cl[1]
        if cnt < 3 or cw < 55.0 or ch < 45.0 or cw > page_w * 0.85 or ch > page_h * 0.80:
            continue
        # Expand slightly to encompass nearby axis labels & grid lines
        box = (
            max(0.0, cl[0] - 32.0),
            max(0.0, cl[1] - 24.0),
            min(page_w, cl[2] + 24.0),
            min(page_h, cl[3] + 24.0),
        )
        words_in_box = [
            w
            for w in words
            if _boxes_overlap(
                (float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"])),
                box,
                pad=0.0,
            )
        ]
        # Charts contain sparse numeric/category labels alongside bars, not code snippets or prose
        joined_tokens = " ".join(str(w.get("text", "")) for w in words_in_box)
        if "<" in joined_tokens and ">" in joined_tokens:
            continue
        if len(words_in_box) <= 18:
            result.append(box)
    return result


def _extract_background_shapes(
    page: pdfplumber.page.Page,
    *,
    excluded_boxes: list[tuple[float, float, float, float]],
) -> tuple[tuple[int, int, int] | None, list[_BgShapeSpec]]:
    """Extract full-slide fill plus native non-table decorative cards, banners, and rules."""
    page_w = float(page.width)
    page_h = float(page.height)
    page_area = max(page_w * page_h, 1.0)
    slide_bg: tuple[int, int, int] | None = None
    shapes: list[_BgShapeSpec] = []

    for r in page.rects or []:
        x0 = max(0.0, float(r.get("x0", 0.0)))
        top = max(0.0, float(r.get("top", 0.0)))
        x1 = min(page_w, float(r.get("x1", 0.0)))
        bot = min(page_h, float(r.get("bottom", 0.0)))
        rw = x1 - x0
        rh = bot - top
        if rw < 3.0 or rh < 1.5:
            continue

        has_fill = bool(r.get("fill", False))
        has_stroke = bool(r.get("stroke", False))
        fill_rgb = pdf_color_to_rgb(r.get("non_stroking_color")) if has_fill else None
        stroke_rgb = pdf_color_to_rgb(r.get("stroking_color")) if has_stroke else None
        lw = float(r.get("linewidth", 0.75) or 0.75)

        if (rw * rh) / page_area >= 0.85:
            if fill_rgb is not None and not is_near_white(fill_rgb):
                slide_bg = fill_rgb
            continue

        if any(_boxes_overlap((x0, top, x1, bot), eb, pad=1.0) for eb in excluded_boxes):
            continue

        if (fill_rgb is None or is_near_white(fill_rgb)) and stroke_rgb is None:
            continue

        shapes.append(
            _BgShapeSpec(
                x0=x0,
                top=top,
                x1=x1,
                bottom=bot,
                fill_rgb=fill_rgb if (fill_rgb and not is_near_white(fill_rgb)) else None,
                stroke_rgb=stroke_rgb,
                stroke_width_pt=max(0.5, min(6.0, lw)),
            )
        )

    # Also emit visible horizontal/vertical divider rules outside tables & diagrams
    for ln in page.lines or []:
        x0 = max(0.0, float(ln.get("x0", 0.0)))
        top = max(0.0, float(ln.get("top", 0.0)))
        x1 = min(page_w, float(ln.get("x1", 0.0)))
        bot = min(page_h, float(ln.get("bottom", 0.0)))
        lw = max(0.6, min(4.0, float(ln.get("linewidth", 0.75) or 0.75)))
        dx = abs(x1 - x0)
        dy = abs(bot - top)
        if dx < 20.0 and dy < 20.0:
            continue
        if dx > 2.5 and dy > 2.5:
            continue
        box = (min(x0, x1), min(top, bot), max(x0, x1), max(top, bot))
        if any(_boxes_overlap(box, eb, pad=1.0) for eb in excluded_boxes):
            continue
        rgb = pdf_color_to_rgb(ln.get("stroking_color")) or (148, 163, 184)
        if is_near_white(rgb):
            continue
        shapes.append(
            _BgShapeSpec(
                x0=box[0],
                top=box[1],
                x1=max(box[2], box[0] + lw),
                bottom=max(box[3], box[1] + lw),
                fill_rgb=rgb,
                stroke_rgb=None,
                stroke_width_pt=0.0,
            )
        )

    # Paint larger shapes first so smaller foreground callout boxes sit on top
    shapes.sort(key=lambda s: -((s.x1 - s.x0) * (s.bottom - s.top)))
    return (slide_bg, shapes)


def _lookup_backdrop_color(
    box: tuple[float, float, float, float],
    bg_shapes: list[_BgShapeSpec],
    slide_bg: tuple[int, int, int] | None,
) -> tuple[int, int, int] | None:
    cx = (box[0] + box[2]) * 0.5
    cy = (box[1] + box[3]) * 0.5
    best_area = float("inf")
    best_rgb = slide_bg
    for s in bg_shapes:
        if (
            s.fill_rgb is not None
            and s.x0 - 2.0 <= cx <= s.x1 + 2.0
            and s.top - 2.0 <= cy <= s.bottom + 2.0
        ):
            area = (s.x1 - s.x0) * (s.bottom - s.top)
            if area < best_area:
                best_area = area
                best_rgb = s.fill_rgb
    return best_rgb


def _extract_slide_text_blocks(
    *,
    page: pdfplumber.page.Page,
    excluded_boxes: list[tuple[float, float, float, float]],
    underline_segments: list[tuple[float, float, float]],
    hyperlink_boxes: list[tuple[tuple[float, float, float, float], str]],
    bg_shapes: list[_BgShapeSpec],
    slide_bg: tuple[int, int, int] | None,
) -> list[_TextBlock]:
    """Cluster non-table chars into column-aware horizontal segments and coherent textboxes."""
    chars = [
        ch
        for ch in (page.chars or [])
        if str(ch.get("text", "")) != "" and not _char_center_in_any_box(ch, excluded_boxes)
    ]
    if not chars:
        return []

    page_w = float(page.width)
    sizes = [float(c.get("size", 11.0) or 11.0) for c in chars if str(c.get("text", "")).strip()]
    med_sz = statistics.median(sizes) if sizes else 11.0
    sub_cutoff = min(8.5, med_sz * 0.55)

    # Defer only genuine tiny superscript/subscript glyphs; keep all normal text sizes as anchors
    anchors = [
        ch
        for ch in chars
        if str(ch.get("text", "")).strip() and float(ch.get("size", 11.0) or 11.0) >= sub_cutoff
    ] or [ch for ch in chars if str(ch.get("text", "")).strip()]

    raw_rows: list[tuple[float, list[dict[str, Any]]]] = []
    for ch in sorted(
        anchors,
        key=lambda c: ((float(c["top"]) + float(c["bottom"])) * 0.5, float(c["x0"])),
    ):
        ym = (float(ch["top"]) + float(ch["bottom"])) * 0.5
        ch_h = max(float(ch["bottom"]) - float(ch["top"]), float(ch.get("size", 10.0) or 10.0))
        tol = max(3.0, min(9.0, ch_h * 0.42))
        if raw_rows and abs(ym - raw_rows[-1][0]) <= tol:
            raw_rows[-1][1].append(ch)
        else:
            raw_rows.append((ym, [ch]))

    # Re-attach small script chars and original PDF space glyphs without dropping any glyph
    anchor_ids = {id(c) for _, grp in raw_rows for c in grp}
    for ch in chars:
        if id(ch) in anchor_ids:
            continue
        ym = (float(ch["top"]) + float(ch["bottom"])) * 0.5
        if not raw_rows:
            if str(ch.get("text", "")).strip():
                raw_rows.append((ym, [ch]))
            continue
        best_i = min(range(len(raw_rows)), key=lambda i: abs(raw_rows[i][0] - ym))
        if abs(raw_rows[best_i][0] - ym) <= max(10.0, med_sz * 0.95):
            raw_rows[best_i][1].append(ch)
        elif str(ch.get("text", "")).strip():
            raw_rows.append((ym, [ch]))

    # Split each visual Y-row at wide horizontal gaps while retaining original space characters
    segments: list[_LineSeg] = []
    for _, row_chars in raw_rows:
        ordered = sorted(row_chars, key=lambda c: float(c["x0"]))
        non_ws = [c for c in ordered if str(c.get("text", "")).strip()]
        if not non_ws:
            continue

        row_szs = [float(c.get("size", 11.0) or 11.0) for c in non_ws]
        row_sz = statistics.median(row_szs) if row_szs else 11.0
        split_gap = max(20.0, row_sz * 2.0)

        col_chunks: list[list[dict[str, Any]]] = [[]]
        last_non_ws_x1: float | None = None
        for ch in ordered:
            is_space = not str(ch.get("text", "")).strip()
            cx0 = float(ch["x0"])
            if not is_space and last_non_ws_x1 is not None and (cx0 - last_non_ws_x1) > split_gap:
                col_chunks.append([ch])
            else:
                if col_chunks[-1] or not is_space:
                    col_chunks[-1].append(ch)
            if not is_space:
                last_non_ws_x1 = float(ch["x1"])

        for chunk in col_chunks:
            while chunk and not str(chunk[0].get("text", "")).strip():
                chunk.pop(0)
            while chunk and not str(chunk[-1].get("text", "")).strip():
                chunk.pop()
            if not chunk:
                continue
            runs, sx0, sx1, avg_sz = build_runs_from_chars(
                chunk, underline_segments, hyperlink_boxes
            )
            cleaned_runs = [
                StyledTextRun(
                    text=sanitize_xml_text(r.text),
                    font_family=r.font_family,
                    font_size_pt=r.font_size_pt,
                    bold=r.bold,
                    italic=r.italic,
                    underline=r.underline,
                    script_mode=r.script_mode,
                    is_monospace=r.is_monospace,
                    color_rgb=r.color_rgb,
                    highlight_rgb=r.highlight_rgb,
                    hyperlink_uri=r.hyperlink_uri,
                )
                for r in runs
                if sanitize_xml_text(r.text)
            ]
            if not cleaned_runs:
                continue
            stop = min(float(c["top"]) for c in chunk)
            sbot = max(float(c["bottom"]) for c in chunk)
            bg_rgb = _lookup_backdrop_color((sx0, stop, sx1, sbot), bg_shapes, slide_bg)
            wd_align = infer_paragraph_alignment(sx0, sx1, 36.0, max(page_w - 36.0, 120.0))
            segments.append(
                _LineSeg(
                    x0=sx0,
                    top=stop,
                    x1=sx1,
                    bottom=sbot,
                    avg_size_pt=avg_sz,
                    runs=tuple(cleaned_runs),
                    alignment=ALIGN_TO_PPT.get(wd_align, PP_ALIGN.LEFT),
                    bg_rgb=bg_rgb,
                )
            )

    if not segments:
        return []

    # Group vertically adjacent segments that belong to the same column & styling block
    segments.sort(key=lambda s: (s.top, s.x0))
    blocks: list[list[_LineSeg]] = []
    for seg in segments:
        placed = False
        seg_w = max(seg.x1 - seg.x0, 1.0)
        for grp in reversed(blocks):
            last = grp[-1]
            line_h = max(last.bottom - last.top, last.avg_size_pt, 10.0)
            v_gap = seg.top - last.bottom
            if v_gap < -line_h * 0.4 or v_gap > max(7.0, line_h * 0.85):
                continue
            if abs(seg.avg_size_pt - last.avg_size_pt) > max(2.8, last.avg_size_pt * 0.25):
                continue
            if seg.bg_rgb != last.bg_rgb:
                continue
            gx0 = min(item.x0 for item in grp)
            gx1 = max(item.x1 for item in grp)
            horiz_overlap = min(seg.x1, gx1) - max(seg.x0, gx0)
            same_left = abs(seg.x0 - last.x0) <= 24.0
            same_center = abs(((seg.x0 + seg.x1) * 0.5) - ((gx0 + gx1) * 0.5)) <= 22.0
            if (horiz_overlap > min(seg_w, gx1 - gx0) * 0.35) and (same_left or same_center):
                grp.append(seg)
                placed = True
                break
        if not placed:
            blocks.append([seg])

    return [
        _TextBlock(
            x0=min(s.x0 for s in grp),
            top=min(s.top for s in grp),
            x1=max(s.x1 for s in grp),
            bottom=max(s.bottom for s in grp),
            lines=tuple(grp),
        )
        for grp in blocks
    ]


def _apply_run_style(
    ppt_run: Any,
    spec: StyledTextRun,
    *,
    scale: float,
    backdrop_rgb: tuple[int, int, int] | None,
    has_backdrop_graphic: bool,
) -> None:
    ppt_run.text = sanitize_xml_text(spec.text)
    font = ppt_run.font
    font.name = spec.font_family or "Calibri"
    font.size = Pt(max(5.5, min(96.0, spec.font_size_pt * scale)))
    font.bold = bool(spec.bold)
    font.italic = bool(spec.italic)
    font.underline = bool(spec.underline)

    rgb = spec.color_rgb
    if rgb is not None:
        if is_near_white(rgb) and not has_backdrop_graphic and not is_dark_color(backdrop_rgb):
            rgb = (15, 23, 42)
        font.color.rgb = RGBColor(*rgb)
    elif is_dark_color(backdrop_rgb):
        font.color.rgb = RGBColor(255, 255, 255)
    else:
        font.color.rgb = RGBColor(15, 23, 42)

    if spec.script_mode in ("superscript", "subscript"):
        rpr = ppt_run._r.get_or_add_rPr()
        rpr.set("baseline", "30000" if spec.script_mode == "superscript" else "-25000")

    if spec.hyperlink_uri:
        with contextlib.suppress(Exception):
            ppt_run.hyperlink.address = spec.hyperlink_uri


def _set_ppt_cell_borders(
    cell: Any,
    *,
    top: bool,
    bottom: bool,
    left: bool,
    right: bool,
    color_hex: str,
) -> None:
    """Apply clean DrawingML cell borders in valid OOXML CT_TableCellProperties child order."""
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    for tag_name in ("a:lnL", "a:lnR", "a:lnT", "a:lnB"):
        existing = tc_pr.find(qn(tag_name))
        if existing is not None:
            tc_pr.remove(existing)

    border_specs = [("lnL", left), ("lnR", right), ("lnT", top), ("lnB", bottom)]
    for insert_idx, (ln_name, enabled) in enumerate(border_specs):
        ln = etree.Element(f"{{{_A_NS}}}{ln_name}", w="6350" if enabled else "0")
        if enabled:
            solid = etree.SubElement(ln, f"{{{_A_NS}}}solidFill")
            etree.SubElement(solid, f"{{{_A_NS}}}srgbClr", val=color_hex)
        else:
            etree.SubElement(ln, f"{{{_A_NS}}}noFill")
        tc_pr.insert(insert_idx, ln)


def _add_native_table(
    slide: Any,
    spec: ExtractedTableSpec,
    *,
    ox: float,
    oy: float,
    scale: float,
    slide_w_pt: float,
    slide_h_pt: float,
) -> None:
    n_rows = len(spec.rows)
    n_cols = len(spec.rows[0]) if n_rows else 0
    if n_rows <= 0 or n_cols <= 0:
        return

    bx0 = max(2.0, ox + spec.bbox[0] * scale)
    by0 = max(2.0, oy + spec.bbox[1] * scale)
    bw = max(24.0 * n_cols, min(slide_w_pt - bx0 - 2.0, (spec.bbox[2] - spec.bbox[0]) * scale))
    bh = max(14.0 * n_rows, min(slide_h_pt - by0 - 2.0, (spec.bbox[3] - spec.bbox[1]) * scale))

    tbl_shape = slide.shapes.add_table(n_rows, n_cols, Pt(bx0), Pt(by0), Pt(bw), Pt(bh))
    tbl = tbl_shape.table

    total_w = sum(spec.col_widths_pt) or 1.0
    for c_idx, cw in enumerate(spec.col_widths_pt[:n_cols]):
        tbl.columns[c_idx].width = Pt(max(14.0, (cw / total_w) * bw))

    total_h = sum(spec.row_heights_pt) or 1.0
    for r_idx, rh in enumerate(spec.row_heights_pt[:n_rows]):
        tbl.rows[r_idx].height = Pt(max(12.0, (rh / total_h) * bh))

    slave_cells: set[tuple[int, int]] = set()
    for m in spec.merges:
        if 0 <= m.top_row <= m.bottom_row < n_rows and 0 <= m.left_col <= m.right_col < n_cols:
            tl = tbl.cell(m.top_row, m.left_col)
            br = tbl.cell(m.bottom_row, m.right_col)
            if tl._tc is not br._tc:
                tl.merge(br)
            for rr in range(m.top_row, m.bottom_row + 1):
                for cc in range(m.left_col, m.right_col + 1):
                    if (rr, cc) != (m.top_row, m.left_col):
                        slave_cells.add((rr, cc))

    for r_idx, row_cells in enumerate(spec.rows):
        for c_idx, cell_spec in enumerate(row_cells):
            if (r_idx, c_idx) in slave_cells:
                continue
            cell = tbl.cell(r_idx, c_idx)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = Pt(3.0)
            cell.margin_right = Pt(3.0)
            cell.margin_top = Pt(1.5)
            cell.margin_bottom = Pt(1.5)

            cell_bg_rgb: tuple[int, int, int] | None = None
            if cell_spec.bg_hex and len(cell_spec.bg_hex) == 6:
                try:
                    cell_bg_rgb = (
                        int(cell_spec.bg_hex[0:2], 16),
                        int(cell_spec.bg_hex[2:4], 16),
                        int(cell_spec.bg_hex[4:6], 16),
                    )
                    cell.fill.solid()
                    cell.fill.fore_color.rgb = RGBColor(*cell_bg_rgb)
                except ValueError:
                    cell.fill.background()
            else:
                cell.fill.background()

            _set_ppt_cell_borders(
                cell,
                top=cell_spec.border_top,
                bottom=cell_spec.border_bottom,
                left=cell_spec.border_left,
                right=cell_spec.border_right,
                color_hex=cell_spec.border_color_hex or "CBD5E1",
            )

            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = ALIGN_TO_PPT.get(cell_spec.alignment, PP_ALIGN.LEFT)
            for run_spec in cell_spec.runs:
                ppt_run = p.add_run()
                _apply_run_style(
                    ppt_run,
                    run_spec,
                    scale=scale,
                    backdrop_rgb=cell_bg_rgb,
                    has_backdrop_graphic=False,
                )


def _sample_region_colors(
    img_rgb: np.ndarray,
    box_px: tuple[int, int, int, int],
) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    """Estimate background color and foreground ink RGB of an OCR line region."""
    h, w = img_rgb.shape[:2]
    px0 = max(0, box_px[0])
    py0 = max(0, box_px[1])
    px1 = min(w, box_px[2])
    py1 = min(h, box_px[3])
    if px1 - px0 < 4 or py1 - py0 < 4:
        return ((255, 255, 255), (15, 23, 42))

    patch = img_rgb[py0:py1, px0:px1]
    border_pixels = np.concatenate(
        [patch[0, :], patch[-1, :], patch[:, 0], patch[:, -1]],
        axis=0,
    )
    bg_med = np.median(border_pixels, axis=0)
    bg_rgb = (int(bg_med[0]), int(bg_med[1]), int(bg_med[2]))

    # Foreground ink pixels = those furthest from local background color
    dist = np.linalg.norm(patch.astype(np.float32) - bg_med.astype(np.float32), axis=2)
    mask = dist > 35.0
    if np.any(mask):
        fg_med = np.median(patch[mask], axis=0)
        fg_rgb = (int(fg_med[0]), int(fg_med[1]), int(fg_med[2]))
    else:
        fg_rgb = (255, 255, 255) if rgb_luminance(bg_rgb) < 0.45 else (15, 23, 42)
    return (bg_rgb, fg_rgb)


def _extract_non_text_artwork_boxes(
    img_rgb: np.ndarray,
    ocr_lines: list[OcrLine],
    page_w_pt: float,
    page_h_pt: float,
) -> list[tuple[tuple[float, float, float, float], tuple[int, int, int]]]:
    """Detect colored banners behind OCR text vs photo/artwork contours outside OCR boxes."""
    img_h, img_w = img_rgb.shape[:2]
    sx = img_w / max(page_w_pt, 1.0)
    sy = img_h / max(page_h_pt, 1.0)

    gray = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2GRAY)
    non_white = (gray < 238).astype(np.uint8) * 255

    # Erase text strokes cleanly inside OCR line masks to reveal pure shapes/photos
    for ln in ocr_lines:
        px0 = max(0, int(ln.x_min * sx) - 2)
        py0 = max(0, int(ln.y_min * sy) - 2)
        px1 = min(img_w, int(ln.x_max * sx) + 2)
        py1 = min(img_h, int(ln.y_max * sy) + 2)
        non_white[py0:py1, px0:px1] = 0

    contours, _ = cv2.findContours(non_white, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out: list[tuple[tuple[float, float, float, float], tuple[int, int, int]]] = []
    page_area_px = max(img_w * img_h, 1)
    for cnt in contours:
        x, y, cw, ch = cv2.boundingRect(cnt)
        if (cw * ch) / page_area_px < 0.015 or cw < 32 or ch < 20:
            continue
        box_pt = (x / sx, y / sy, (x + cw) / sx, (y + ch) / sy)
        patch = img_rgb[y : y + ch, x : x + cw]
        med = np.median(patch.reshape(-1, 3), axis=0)
        out.append((box_pt, (int(med[0]), int(med[1]), int(med[2]))))
    return out


async def build_pptx_from_pdf(
    *,
    ctx: ConverterContext,
    pdf_path: Path,
    out_path: Path,
    mode: str,
) -> dict[str, object]:
    """Build high-fidelity PPTX from PDF using Strategy 1/2/3 modular pipeline."""
    loop = asyncio.get_running_loop()
    prs = pptx.Presentation()
    blank_layout = prs.slide_layouts[6]

    if mode == "images":
        pdf_doc = pdfium.PdfDocument(str(pdf_path))
        try:
            page_count = len(pdf_doc)
            if page_count <= 0:
                raise PermanentJobError("CORRUPT_INPUT", "PDF contains zero pages.")

            p0 = pdf_doc[0]
            try:
                base_w = _clamp_slide_pt(float(p0.get_width()))
                base_h = _clamp_slide_pt(float(p0.get_height()))
            finally:
                p0.close()

            prs.slide_width = Pt(base_w)
            prs.slide_height = Pt(base_h)

            for idx in range(page_count):
                await ctx.check_cancelled()
                page = pdf_doc[idx]
                try:
                    pw = max(1.0, float(page.get_width()))
                    ph = max(1.0, float(page.get_height()))
                finally:
                    page.close()

                img_pil = _render_pdfium_page_rgb(pdf_doc, idx, dpi=180.0)
                png_path = ctx.sandbox.scratch_dir / f"slide_snap_{idx:04d}.png"
                await loop.run_in_executor(None, _save_pil_png, img_pil, png_path)

                slide = prs.slides.add_slide(blank_layout)
                scale = min(base_w / pw, base_h / ph)
                disp_w = pw * scale
                disp_h = ph * scale
                ox = (base_w - disp_w) * 0.5
                oy = (base_h - disp_h) * 0.5
                slide.shapes.add_picture(
                    str(png_path), Pt(ox), Pt(oy), width=Pt(disp_w), height=Pt(disp_h)
                )

                if idx == page_count - 1 or idx % 3 == 0:
                    pct = 24 + int(((idx + 1) / page_count) * 60)
                    await ctx.emit_progress(
                        "converting", f"Rendering slide {idx + 1}/{page_count}...", pct
                    )
                if (idx + 1) % 25 == 0:
                    gc.collect()
        finally:
            pdf_doc.close()

        prs.save(out_path)
        return {
            "slideCount": page_count,
            "origPages": page_count,
            "mode": "images",
            "editableSlides": 0,
            "ocrPagesUsed": 0,
            "visualFallbackPages": list(range(1, page_count + 1)),
            "slideStrategies": [("image", "visual_fallback")] * page_count,
            "origPageWords": [set() for _ in range(page_count)],
        }

    # --- Intelligent Editable Mode (Digital + Selective OCR + Hybrid Graphics) ---
    pdfium_doc = pdfium.PdfDocument(str(pdf_path))
    pike_pdf = pikepdf.open(pdf_path)
    orig_page_words: list[set[str]] = []
    slide_strategies: list[tuple[str, str]] = []
    visual_fallback_pages: list[int] = []
    ocr_pages_used = 0
    seq_img = 0

    try:
        with pdfplumber.open(pdf_path) as plumber_pdf:
            page_count = len(plumber_pdf.pages)
            if page_count <= 0:
                raise PermanentJobError("CORRUPT_INPUT", "PDF contains zero pages.")

            await ctx.emit_progress("converting", "Analyzing PDF structure...", 18)
            profiles, _ = inspect_pdf_document(plumber_pdf, ocr_mode="auto")

            base_w = _clamp_slide_pt(profiles[0].width_pt)
            base_h = _clamp_slide_pt(profiles[0].height_pt)
            prs.slide_width = Pt(base_w)
            prs.slide_height = Pt(base_h)

            for idx, page in enumerate(plumber_pdf.pages):
                await ctx.check_cancelled()
                prof: PageProfile = profiles[idx]
                pw = max(1.0, prof.width_pt)
                ph = max(1.0, prof.height_pt)
                scale = min(base_w / pw, base_h / ph)
                ox = (base_w - pw * scale) * 0.5
                oy = (base_h - ph * scale) * 0.5

                words_raw = page.extract_words() or []
                orig_page_words.append(
                    {
                        str(w.get("text", "")).strip().lower()
                        for w in words_raw
                        if str(w.get("text", "")).strip()
                    }
                )

                slide = prs.slides.add_slide(blank_layout)

                if prof.classification == "scanned":
                    if prof.page_kind == "diagram_graphic":
                        img_pil = _render_pdfium_page_rgb(pdfium_doc, idx, dpi=180.0)
                        png_path = ctx.sandbox.scratch_dir / f"diag_full_{idx:04d}.png"
                        await loop.run_in_executor(None, _save_pil_png, img_pil, png_path)
                        slide.shapes.add_picture(
                            str(png_path),
                            Pt(ox),
                            Pt(oy),
                            width=Pt(pw * scale),
                            height=Pt(ph * scale),
                        )
                        visual_fallback_pages.append(idx + 1)
                        slide_strategies.append(("diagram", "visual_fallback"))
                        continue

                    ocr_lines, img_w, img_h = await loop.run_in_executor(
                        None,
                        lambda i=idx: ocr_pdf_page_with_geometry(pdf_path, i, dpi=200),
                    )
                    if not ocr_lines:
                        img_pil = _render_pdfium_page_rgb(pdfium_doc, idx, dpi=180.0)
                        png_path = ctx.sandbox.scratch_dir / f"scan_full_{idx:04d}.png"
                        await loop.run_in_executor(None, _save_pil_png, img_pil, png_path)
                        slide.shapes.add_picture(
                            str(png_path),
                            Pt(ox),
                            Pt(oy),
                            width=Pt(pw * scale),
                            height=Pt(ph * scale),
                        )
                        visual_fallback_pages.append(idx + 1)
                        slide_strategies.append(("scanned", "visual_fallback"))
                        continue

                    ocr_pages_used += 1
                    slide_strategies.append(("scanned", "hybrid_ocr_editable"))
                    orig_page_words[-1] = {
                        tok.lower()
                        for ln in ocr_lines
                        for tok in ln.text.split()
                        if tok.strip()
                    }

                    scan_pil = _render_pdfium_page_rgb(pdfium_doc, idx, dpi=150.0)
                    scan_np = np.asarray(scan_pil, dtype=np.uint8)
                    sh_h, sh_w = scan_np.shape[:2]
                    sx_px = sh_w / pw
                    sy_px = sh_h / ph

                    # Detect tables in OCR spans & banners/photos behind OCR
                    ocr_tables, consumed_idx = extract_table_from_ocr_lines(ocr_lines, pw)
                    artwork = _extract_non_text_artwork_boxes(scan_np, ocr_lines, pw, ph)
                    for abox, med_rgb in artwork:
                        shape = slide.shapes.add_shape(
                            MSO_SHAPE.RECTANGLE,
                            Pt(ox + abox[0] * scale),
                            Pt(oy + abox[1] * scale),
                            Pt((abox[2] - abox[0]) * scale),
                            Pt((abox[3] - abox[1]) * scale),
                        )
                        shape.fill.solid()
                        shape.fill.fore_color.rgb = RGBColor(*med_rgb)
                        shape.line.fill.background()

                    for tspec in ocr_tables:
                        _add_native_table(
                            slide,
                            tspec,
                            ox=ox,
                            oy=oy,
                            scale=scale,
                            slide_w_pt=base_w,
                            slide_h_pt=base_h,
                        )

                    for l_idx, ln in enumerate(ocr_lines):
                        if l_idx in consumed_idx:
                            continue
                        clean_txt = sanitize_xml_text(ln.text)
                        if not clean_txt:
                            continue
                        px_box = (
                            int(ln.x_min * sx_px),
                            int(ln.y_min * sy_px),
                            int(ln.x_max * sx_px),
                            int(ln.y_max * sy_px),
                        )
                        _, fg_rgb = _sample_region_colors(scan_np, px_box)
                        bw_pt = max(24.0, (ln.x_max - ln.x_min) * scale * 1.08)
                        bh_pt = max(14.0, (ln.y_max - ln.y_min) * scale * 1.18)
                        tb = slide.shapes.add_textbox(
                            Pt(max(2.0, ox + ln.x_min * scale)),
                            Pt(max(2.0, oy + ln.y_min * scale)),
                            Pt(min(base_w - 4.0, bw_pt)),
                            Pt(bh_pt),
                        )
                        tf = tb.text_frame
                        tf.word_wrap = False
                        tf.margin_left = tf.margin_right = Pt(2.0)
                        tf.margin_top = tf.margin_bottom = Pt(1.0)
                        run = tf.paragraphs[0].add_run()
                        run.text = clean_txt
                        run.font.name = "Calibri"
                        font_pt = max(7.0, min(64.0, (ln.y_max - ln.y_min) * scale * 0.72))
                        run.font.size = Pt(font_pt)
                        run.font.bold = (ln.y_max - ln.y_min) >= 18.0
                        run.font.color.rgb = RGBColor(*fg_rgb)
                    scan_pil.close()
                    continue

                # --- Digital or Mixed Page: Strategy 1 Native Editable Objects ---
                slide_strategies.append((prof.classification, "editable_native"))
                underlines = _extract_underline_segments(page)
                hyperlinks = _extract_hyperlink_boxes(page)

                tables = extract_page_tables(
                    page,
                    underline_segments=underlines,
                    hyperlink_boxes=hyperlinks,
                    allow_borderless=not prof.is_fixed_slide,
                )
                pike_page = pike_pdf.pages[idx]
                graphics, seq_img = extract_page_graphics(
                    page=page,
                    pike_page=pike_page,
                    pdfium_doc=pdfium_doc,
                    page_index=idx,
                    tables=tables,
                    scratch_dir=ctx.sandbox.scratch_dir,
                    seq_start=seq_img,
                )

                table_boxes = [t.bbox for t in tables]
                # Keep diagram fallbacks only for true artwork/charts, not text-dense card layouts
                filtered_graphics: list[ExtractedGraphic] = []
                for g in graphics:
                    if not g.is_diagram_fallback:
                        filtered_graphics.append(g)
                        continue
                    words_inside = [
                        w
                        for w in words_raw
                        if _boxes_overlap(
                            (
                                float(w["x0"]),
                                float(w["top"]),
                                float(w["x1"]),
                                float(w["bottom"]),
                            ),
                            g.bbox,
                            pad=0.0,
                        )
                    ]
                    if len(words_inside) <= 18:
                        filtered_graphics.append(g)
                graphics = filtered_graphics

                graphic_boxes = [g.bbox for g in graphics]
                chart_boxes = _extract_chart_crop_boxes(
                    page,
                    excluded_boxes=table_boxes + graphic_boxes,
                )
                if chart_boxes:
                    chart_full = _render_pdfium_page_rgb(pdfium_doc, idx, dpi=200.0)
                    cw_px, ch_px = chart_full.size
                    csx = cw_px / pw
                    csy = ch_px / ph
                    for cbox in chart_boxes:
                        c_crop = (
                            max(0, int(cbox[0] * csx)),
                            max(0, int(cbox[1] * csy)),
                            min(cw_px, int(cbox[2] * csx)),
                            min(ch_px, int(cbox[3] * csy)),
                        )
                        if c_crop[2] - c_crop[0] < 12 or c_crop[3] - c_crop[1] < 12:
                            continue
                        crop_path = ctx.sandbox.scratch_dir / f"chart_{seq_img:04d}.png"
                        _save_pil_png(chart_full.crop(c_crop), crop_path)
                        graphics.append(
                            ExtractedGraphic(
                                bbox=cbox,
                                image_path=crop_path,
                                width_pt=cbox[2] - cbox[0],
                                height_pt=cbox[3] - cbox[1],
                                is_diagram_fallback=True,
                            )
                        )
                        seq_img += 1
                    chart_full.close()

                diagram_boxes = [g.bbox for g in graphics if g.is_diagram_fallback]
                excluded_for_bg = table_boxes + [g.bbox for g in graphics]
                slide_bg, bg_shapes = _extract_background_shapes(
                    page, excluded_boxes=excluded_for_bg
                )

                # Layer 1: Slide background fill + native vector banners/cards
                if slide_bg is not None:
                    slide.background.fill.solid()
                    slide.background.fill.fore_color.rgb = RGBColor(*slide_bg)

                for bg in bg_shapes:
                    sh = slide.shapes.add_shape(
                        MSO_SHAPE.RECTANGLE,
                        Pt(ox + bg.x0 * scale),
                        Pt(oy + bg.top * scale),
                        Pt(max(1.5, (bg.x1 - bg.x0) * scale)),
                        Pt(max(1.5, (bg.bottom - bg.top) * scale)),
                    )
                    if bg.fill_rgb is not None:
                        sh.fill.solid()
                        sh.fill.fore_color.rgb = RGBColor(*bg.fill_rgb)
                    else:
                        sh.fill.background()
                    if bg.stroke_rgb is not None:
                        sh.line.color.rgb = RGBColor(*bg.stroke_rgb)
                        sh.line.width = Pt(bg.stroke_width_pt * scale)
                    else:
                        sh.line.fill.background()

                # Layer 2: Embedded raster images & vector chart/diagram crops
                for g in graphics:
                    if not g.image_path.is_file():
                        continue
                    gx = ox + g.bbox[0] * scale
                    gy = oy + g.bbox[1] * scale
                    gw = max(6.0, g.width_pt * scale)
                    gh = max(6.0, g.height_pt * scale)
                    slide.shapes.add_picture(
                        str(g.image_path), Pt(gx), Pt(gy), width=Pt(gw), height=Pt(gh)
                    )

                # Layer 3: Native editable tables
                for tbl_spec in tables:
                    _add_native_table(
                        slide,
                        tbl_spec,
                        ox=ox,
                        oy=oy,
                        scale=scale,
                        slide_w_pt=base_w,
                        slide_h_pt=base_h,
                    )

                # Layer 4: Column-aware grouped editable textboxes
                excluded_text = table_boxes + diagram_boxes
                text_blocks = _extract_slide_text_blocks(
                    page=page,
                    excluded_boxes=excluded_text,
                    underline_segments=underlines,
                    hyperlink_boxes=hyperlinks,
                    bg_shapes=bg_shapes,
                    slide_bg=slide_bg,
                )

                for blk in text_blocks:
                    bx0 = max(2.0, ox + blk.x0 * scale - 2.0)
                    by0 = max(2.0, oy + blk.top * scale - 1.5)
                    raw_w = max(16.0, (blk.x1 - blk.x0) * scale)
                    width_slack = max(10.0, raw_w * 0.08)
                    bw_pt = min(base_w - bx0 - 2.0, raw_w + width_slack)
                    raw_h = max(12.0, (blk.bottom - blk.top) * scale)
                    bh_pt = min(base_h - by0 - 2.0, raw_h + max(4.0, 2.0 * len(blk.lines)))

                    tb = slide.shapes.add_textbox(
                        Pt(bx0), Pt(by0), Pt(max(16.0, bw_pt)), Pt(max(12.0, bh_pt))
                    )
                    tf = tb.text_frame
                    tf.word_wrap = len(blk.lines) > 1 or raw_w >= (pw * scale * 0.65)
                    tf.margin_left = Pt(2.0)
                    tf.margin_right = Pt(2.0)
                    tf.margin_top = Pt(1.0)
                    tf.margin_bottom = Pt(1.0)

                    blk_cx = (blk.x0 + blk.x1) * 0.5
                    blk_cy = (blk.top + blk.bottom) * 0.5
                    has_backdrop_img = any(
                        gb[0] <= blk_cx <= gb[2] and gb[1] <= blk_cy <= gb[3]
                        for gb in graphic_boxes
                    )

                    for l_i, line_seg in enumerate(blk.lines):
                        para = tf.paragraphs[0] if l_i == 0 else tf.add_paragraph()
                        para.alignment = line_seg.alignment
                        para.space_before = Pt(0.0)
                        para.space_after = Pt(1.5 if l_i + 1 < len(blk.lines) else 0.0)
                        for run_spec in line_seg.runs:
                            r = para.add_run()
                            _apply_run_style(
                                r,
                                run_spec,
                                scale=scale,
                                backdrop_rgb=line_seg.bg_rgb,
                                has_backdrop_graphic=has_backdrop_img,
                            )

                if idx == page_count - 1 or idx % 3 == 0:
                    pct = 24 + int(((idx + 1) / page_count) * 60)
                    await ctx.emit_progress(
                        "converting", f"Rebuilding slide {idx + 1}/{page_count}...", pct
                    )
                if (idx + 1) % 25 == 0:
                    gc.collect()
    finally:
        pike_pdf.close()
        pdfium_doc.close()

    prs.save(out_path)
    return {
        "slideCount": page_count,
        "origPages": page_count,
        "mode": "editable",
        "ocrPagesUsed": ocr_pages_used,
        "visualFallbackPages": visual_fallback_pages,
        "slideStrategies": slide_strategies,
        "origPageWords": orig_page_words,
    }
