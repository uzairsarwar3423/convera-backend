"""Document-aware PDF -> DOCX layout reconstructor combining digital, mixed, and OCR pipelines."""

from __future__ import annotations

import asyncio
import gc
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import docx
import numpy as np
import pdfplumber
import pikepdf
import pypdfium2 as pdfium
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.shared import Pt
from PIL import Image

from convera_engine.converters.ocr_helper import OcrLine, ocr_pdf_page_with_geometry
from convera_engine.converters.pdf_docx.images import ExtractedGraphic, extract_page_graphics
from convera_engine.converters.pdf_docx.inspector import (
    DocumentHeaderFooterSummary,
    PageProfile,
    inspect_pdf_document,
)
from convera_engine.converters.pdf_docx.ir import PageKind, ReconstructionMode
from convera_engine.converters.pdf_docx.styling import (
    StyledTextRun,
    add_page_number_field,
    append_styled_runs,
    configure_layout_grid_cell,
    detect_list_prefix,
    infer_paragraph_alignment,
    is_dark_color,
    is_near_white,
    pdf_color_to_rgb,
    rgb_luminance,
    sanitize_xml_text,
    set_section_columns,
)
from convera_engine.converters.pdf_docx.tables import (
    build_runs_from_chars,
    extract_page_tables,
    extract_table_from_ocr_lines,
    render_table_into_docx,
)
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext


@dataclass(frozen=True, slots=True)
class FlowLine:
    """Single non-table line with style metadata and column/indentation geometry."""

    x0: float
    x1: float
    top: float
    bottom: float
    avg_size_pt: float
    text: str
    runs: tuple[StyledTextRun, ...]
    alignment: WD_ALIGN_PARAGRAPH
    right_tab_pos_pt: float | None = None


@dataclass(frozen=True, slots=True)
class ParagraphBlock:
    """Cohesive reconstructed paragraph, heading, or list item ready for Word output."""

    x0: float
    x1: float
    top: float
    bottom: float
    left_indent_pt: float
    space_before_pt: float
    space_after_pt: float
    line_spacing_ratio: float
    alignment: WD_ALIGN_PARAGRAPH
    heading_level: int | None
    list_kind: str | None  # 'bullet' | 'number' | None
    is_footnote: bool
    runs: tuple[StyledTextRun, ...]
    right_tab_pos_pt: float | None = None


def _char_center_in_any_box(
    ch: dict[str, Any],
    boxes: list[tuple[float, float, float, float]],
) -> bool:
    cx = (float(ch.get("x0", 0.0)) + float(ch.get("x1", 0.0))) * 0.5
    cy = (float(ch.get("top", 0.0)) + float(ch.get("bottom", 0.0))) * 0.5
    for x0, top, x1, bot in boxes:
        if x0 - 1.5 <= cx <= x1 + 1.5 and top - 1.5 <= cy <= bot + 1.5:
            return True
    return False


def _extract_underline_segments(page: pdfplumber.page.Page) -> list[tuple[float, float, float]]:
    segs: list[tuple[float, float, float]] = []
    for ln in page.lines or []:
        y0 = float(ln.get("top", 0.0))
        y1 = float(ln.get("bottom", 0.0))
        x0 = float(ln.get("x0", 0.0))
        x1 = float(ln.get("x1", 0.0))
        if abs(y1 - y0) <= 2.5 and x1 - x0 >= 6.0:
            segs.append((x0, (y0 + y1) * 0.5, x1))
    for rect in page.rects or []:
        y0 = float(rect.get("top", 0.0))
        y1 = float(rect.get("bottom", 0.0))
        x0 = float(rect.get("x0", 0.0))
        x1 = float(rect.get("x1", 0.0))
        if 0.0 < (y1 - y0) <= 2.5 and x1 - x0 >= 6.0:
            segs.append((x0, y1, x1))
    return segs


def _extract_hyperlink_boxes(
    page: pdfplumber.page.Page,
) -> list[tuple[tuple[float, float, float, float], str]]:
    out: list[tuple[tuple[float, float, float, float], str]] = []
    for link in getattr(page, "hyperlinks", None) or []:
        uri = str(link.get("uri", "") or "").strip()
        if not uri:
            continue
        box = (
            float(link.get("x0", 0.0)),
            float(link.get("top", 0.0)),
            float(link.get("x1", 0.0)),
            float(link.get("bottom", 0.0)),
        )
        out.append((box, uri))
    return out


def _detect_highlight_rgb(
    line_box: tuple[float, float, float, float],
    rects: list[dict[str, Any]],
    *,
    has_light_text: bool = False,
) -> tuple[int, int, int] | None:
    lx0, ltop, lx1, lbot = line_box
    l_area = max((lx1 - lx0) * (lbot - ltop), 1.0)
    for rect in rects:
        # Stroked-only outline boxes carry fill=False and non_stroking_color=(0,)
        if not rect.get("fill", False):
            continue
        rx0 = float(rect.get("x0", 0.0))
        ry0 = float(rect.get("top", 0.0))
        rx1 = float(rect.get("x1", 0.0))
        ry1 = float(rect.get("bottom", 0.0))
        if rx1 - rx0 > 500 or ry1 - ry0 > 40:
            continue
        ox = max(0.0, min(lx1, rx1) - max(lx0, rx0))
        oy = max(0.0, min(lbot, ry1) - max(ltop, ry0))
        if ox * oy >= l_area * 0.5:
            rgb = pdf_color_to_rgb(rect.get("non_stroking_color"))
            if rgb is not None and not is_near_white(rgb):
                if is_dark_color(rgb) and not has_light_text:
                    continue
                return rgb
    return None


def _build_flow_lines_from_chars(
    *,
    chars: list[dict[str, Any]],
    excluded_boxes: list[tuple[float, float, float, float]],
    underline_segments: list[tuple[float, float, float]],
    hyperlink_boxes: list[tuple[tuple[float, float, float, float], str]],
    rects: list[dict[str, Any]],
    header_cutoff_y: float,
    footer_cutoff_y: float,
    area_left: float,
    area_right: float,
    column_gutter_x: float | None = None,
) -> list[FlowLine]:
    body_chars = [
        ch
        for ch in chars
        if str(ch.get("text", "")) != ""
        and float(ch.get("top", 0.0)) >= header_cutoff_y
        and float(ch.get("bottom", 0.0)) <= footer_cutoff_y
        and not _char_center_in_any_box(ch, excluded_boxes)
    ]
    if not body_chars:
        return []

    # Bucket anchor characters first so smaller superscripts/subscripts stay on their line
    sizes = [float(c.get("size", 11.0) or 11.0) for c in body_chars]
    med_char_sz = statistics.median(sizes) if sizes else 11.0
    anchor_chars = [
        c for c in body_chars if float(c.get("size", 11.0) or 11.0) >= med_char_sz * 0.76
    ]
    script_chars = [
        c for c in body_chars if float(c.get("size", 11.0) or 11.0) < med_char_sz * 0.76
    ]
    if not anchor_chars:
        anchor_chars = list(body_chars)
        script_chars = []

    anchor_chars.sort(key=lambda c: (float(c.get("top", 0.0)), float(c.get("x0", 0.0))))
    line_buckets: list[list[dict[str, Any]]] = []
    for ch in anchor_chars:
        ctop = float(ch.get("top", 0.0))
        csize = float(ch.get("size", 11.0) or 11.0)
        tol = max(3.5, csize * 0.42)
        if line_buckets:
            last_top = float(line_buckets[-1][0].get("top", 0.0))
            if abs(ctop - last_top) <= tol:
                line_buckets[-1].append(ch)
                continue
        line_buckets.append([ch])

    # Attach superscripts/subscripts to closest overlapping anchor bucket vertically
    for ch in script_chars:
        smid = (float(ch.get("top", 0.0)) + float(ch.get("bottom", 0.0))) * 0.5
        best_bucket: list[dict[str, Any]] | None = None
        best_dist = 1e9
        for bucket in line_buckets:
            btop = min(float(b.get("top", 0.0)) for b in bucket)
            bbot = max(float(b.get("bottom", 0.0)) for b in bucket)
            bsz = max(6.0, float(bucket[0].get("size", med_char_sz) or med_char_sz))
            if (btop - bsz * 0.45) <= smid <= (bbot + bsz * 0.42):
                dist = abs(smid - (btop + bbot) * 0.5)
                if dist < best_dist:
                    best_dist = dist
                    best_bucket = bucket
        if best_bucket is not None:
            best_bucket.append(ch)
        else:
            line_buckets.append([ch])

    line_buckets.sort(key=lambda b: min(float(c.get("top", 0.0)) for c in b))

    flow_lines: list[FlowLine] = []
    avail_w = max(area_right - area_left, 1.0)
    # Split 2-column horizontal buckets at column_gutter_x before assembling FlowLines
    split_buckets: list[list[dict[str, Any]]] = []
    for bucket in line_buckets:
        if column_gutter_x is not None:
            left_b = [
                c
                for c in bucket
                if (float(c.get("x0", 0.0)) + float(c.get("x1", 0.0))) * 0.5 <= column_gutter_x
            ]
            right_b = [
                c
                for c in bucket
                if (float(c.get("x0", 0.0)) + float(c.get("x1", 0.0))) * 0.5 > column_gutter_x
            ]
            # Keep truly spanning headings together only when chars bridge across the gutter
            if left_b and right_b:
                max_lx1 = max(float(c.get("x1", 0.0)) for c in left_b)
                min_rx0 = min(float(c.get("x0", 0.0)) for c in right_b)
                if (min_rx0 - max_lx1) >= 12.0:
                    split_buckets.append(left_b)
                    split_buckets.append(right_b)
                    continue
        split_buckets.append(bucket)

    for bucket in split_buckets:
        bucket_sorted = sorted(bucket, key=lambda c: float(c.get("x0", 0.0)))
        split_idx: int | None = None
        best_gap = 0.0
        wide_gap_count = 0
        wide_thresh = max(36.0, avail_w * 0.12)
        for ci in range(len(bucket_sorted) - 1):
            next_x0 = float(bucket_sorted[ci + 1].get("x0", 0.0))
            cur_x1 = float(bucket_sorted[ci].get("x1", 0.0))
            gap_x = next_x0 - cur_x1
            if gap_x >= wide_thresh:
                wide_gap_count += 1
            if gap_x > best_gap:
                best_gap = gap_x
                split_idx = ci + 1

        right_tab_pos_pt: float | None = None
        if (
            column_gutter_x is None
            and wide_gap_count == 1
            and split_idx is not None
            and best_gap >= max(42.0, avail_w * 0.16)
            and float(bucket_sorted[0].get("x0", 0.0)) <= area_left + avail_w * 0.45
        ):
            left_runs, lx0_l, _, avg_sz_l = build_runs_from_chars(
                bucket_sorted[:split_idx], underline_segments, hyperlink_boxes
            )
            right_runs, _, lx1_r, avg_sz_r = build_runs_from_chars(
                bucket_sorted[split_idx:], underline_segments, hyperlink_boxes
            )
            right_plain = "".join(r.text for r in right_runs).strip()
            if (
                left_runs
                and right_runs
                and len(right_plain) <= 48
                and lx1_r >= area_left + avail_w * 0.58
            ):
                runs = (
                    left_runs
                    + [
                        StyledTextRun(
                            text="\t",
                            font_family=left_runs[-1].font_family,
                            font_size_pt=left_runs[-1].font_size_pt,
                        )
                    ]
                    + right_runs
                )
                lx0 = lx0_l
                lx1 = lx1_r
                avg_sz = (avg_sz_l + avg_sz_r) * 0.5
                right_tab_pos_pt = max(120.0, lx1_r - area_left)
            else:
                runs, lx0, lx1, avg_sz = build_runs_from_chars(
                    bucket_sorted, underline_segments, hyperlink_boxes
                )
        else:
            runs, lx0, lx1, avg_sz = build_runs_from_chars(
                bucket_sorted, underline_segments, hyperlink_boxes
            )

        plain = "".join(r.text for r in runs).strip()
        if not plain:
            continue
        ltop = min(float(c.get("top", 0.0)) for c in bucket_sorted)
        lbot = max(float(c.get("bottom", ltop + avg_sz)) for c in bucket_sorted)
        has_light_text = any(
            r.text.strip() and rgb_luminance(r.color_rgb) >= 0.55 for r in runs
        )
        hl_rgb = _detect_highlight_rgb((lx0, ltop, lx1, lbot), rects, has_light_text=has_light_text)
        if hl_rgb is not None:
            runs = [
                StyledTextRun(
                    text=r.text,
                    font_family=r.font_family,
                    font_size_pt=r.font_size_pt,
                    bold=r.bold,
                    italic=r.italic,
                    underline=r.underline,
                    color_rgb=r.color_rgb,
                    highlight_rgb=hl_rgb,
                    hyperlink_uri=r.hyperlink_uri,
                    script_mode=r.script_mode,
                    is_monospace=r.is_monospace,
                )
                for r in runs
            ]
        align = (
            WD_ALIGN_PARAGRAPH.LEFT
            if right_tab_pos_pt is not None
            else infer_paragraph_alignment(lx0, lx1, area_left, area_right)
        )
        flow_lines.append(
            FlowLine(
                x0=lx0,
                x1=lx1,
                top=ltop,
                bottom=lbot,
                avg_size_pt=avg_sz,
                text=plain,
                runs=tuple(runs),
                alignment=align,
                right_tab_pos_pt=right_tab_pos_pt,
            )
        )
    return flow_lines


def _split_columns_reading_order(
    lines: list[FlowLine],
    profile: PageProfile,
) -> list[tuple[list[FlowLine], float, float]]:
    """Order multi-column lines cleanly as (lines, area_left, area_right) reading bands."""
    if profile.column_count < 2 or profile.column_gutter_x is None:
        return [(lines, profile.margin_left, profile.margin_right)]

    gutter = profile.column_gutter_x
    spanning_top: list[FlowLine] = []
    left_col: list[FlowLine] = []
    right_col: list[FlowLine] = []

    for ln in lines:
        if ln.x0 < gutter - 12.0 and ln.x1 > gutter + 12.0:
            spanning_top.append(ln)
        elif (ln.x0 + ln.x1) * 0.5 <= gutter:
            left_col.append(ln)
        else:
            right_col.append(ln)

    bands: list[tuple[list[FlowLine], float, float]] = []
    if spanning_top:
        bands.append((spanning_top, profile.margin_left, profile.margin_right))
    if left_col:
        bands.append((left_col, profile.margin_left, gutter - 6.0))
    if right_col:
        bands.append((right_col, gutter + 6.0, profile.margin_right))
    return bands


def _strip_list_marker_from_runs(
    runs: tuple[StyledTextRun, ...], clean_text: str
) -> tuple[StyledTextRun, ...]:
    full = "".join(r.text for r in runs).strip()
    diff = len(full) - len(clean_text)
    if diff <= 0:
        return runs

    remaining_trim = diff
    updated: list[StyledTextRun] = []
    for r in runs:
        if remaining_trim <= 0:
            updated.append(r)
            continue
        t = r.text
        if not updated:
            t = t.lstrip()
        if len(t) <= remaining_trim:
            remaining_trim -= len(t)
            continue
        sliced = t[remaining_trim:].lstrip() if remaining_trim > 0 else t
        remaining_trim = 0
        if sliced:
            updated.append(
                StyledTextRun(
                    text=sliced,
                    font_family=r.font_family,
                    font_size_pt=r.font_size_pt,
                    bold=r.bold,
                    italic=r.italic,
                    underline=r.underline,
                    color_rgb=r.color_rgb,
                    highlight_rgb=r.highlight_rgb,
                    hyperlink_uri=r.hyperlink_uri,
                    script_mode=r.script_mode,
                    is_monospace=r.is_monospace,
                )
            )
    return tuple(updated) if updated else runs


def _group_lines_into_paragraphs(
    lines: list[FlowLine],
    *,
    area_left: float,
    median_body_size: float,
    page_height_pt: float,
    compact_scale: float = 1.0,
) -> list[ParagraphBlock]:
    if not lines:
        return []

    gaps = [
        lines[i + 1].top - lines[i].bottom
        for i in range(len(lines) - 1)
        if 0.0 <= (lines[i + 1].top - lines[i].bottom) <= 28.0
    ]
    normal_gap = statistics.median(gaps) if gaps else max(3.5, median_body_size * 0.35)

    blocks: list[ParagraphBlock] = []
    buf_lines: list[FlowLine] = [lines[0]]

    def _flush(group: list[FlowLine], space_before: float, next_gap: float) -> ParagraphBlock:
        first = group[0]
        last = group[-1]
        combined_runs: list[StyledTextRun] = []
        for idx_l, ln in enumerate(group):
            if idx_l > 0 and combined_runs:
                prev_txt = combined_runs[-1].text
                if prev_txt.endswith("-") and not prev_txt.endswith(" -"):
                    last_r = combined_runs[-1]
                    combined_runs[-1] = StyledTextRun(
                        text=last_r.text[:-1],
                        font_family=last_r.font_family,
                        font_size_pt=last_r.font_size_pt,
                        bold=last_r.bold,
                        italic=last_r.italic,
                        underline=last_r.underline,
                        color_rgb=last_r.color_rgb,
                        highlight_rgb=last_r.highlight_rgb,
                        hyperlink_uri=last_r.hyperlink_uri,
                        script_mode=last_r.script_mode,
                        is_monospace=last_r.is_monospace,
                    )
                elif not prev_txt.endswith((" ", "\n")):
                    combined_runs.append(
                        StyledTextRun(
                            text=" ",
                            font_family=ln.runs[0].font_family if ln.runs else "Calibri",
                            font_size_pt=ln.avg_size_pt,
                        )
                    )
            combined_runs.extend(ln.runs)

        raw_text = "".join(r.text for r in combined_runs).strip()
        all_bold = all(r.bold for r in combined_runs if r.text.strip()) if combined_runs else False
        avg_sz = statistics.mean(ln.avg_size_pt for ln in group)

        list_kind, cleaned_list_body = detect_list_prefix(raw_text)
        heading_level: int | None = None
        if list_kind is None and len(raw_text) <= 130 and len(group) <= 2:
            if avg_sz >= median_body_size * 1.45:
                heading_level = 1
            elif avg_sz >= median_body_size * 1.22 or (
                avg_sz >= median_body_size * 1.08 and all_bold
            ):
                heading_level = 2

        if list_kind is not None:
            final_runs = _strip_list_marker_from_runs(tuple(combined_runs), cleaned_list_body)
        else:
            final_runs = tuple(combined_runs)

        is_footnote = (
            heading_level is None
            and first.top >= page_height_pt * 0.78
            and avg_sz <= median_body_size * 0.86
        )

        raw_indent = max(0.0, min(72.0, first.x0 - area_left))
        left_indent = 0.0 if raw_indent < 6.0 else raw_indent
        raw_ratio = (normal_gap + avg_sz) / max(avg_sz * 1.15, 6.0)
        line_ratio = min(
            1.32,
            max(0.90, raw_ratio * (compact_scale ** 0.35 if compact_scale < 1.0 else 1.0)),
        )
        space_after = max(
            0.5,
            min(8.0, (next_gap * 0.45 if next_gap > 0 else 2.5) * compact_scale),
        )

        return ParagraphBlock(
            x0=min(ln.x0 for ln in group),
            x1=max(ln.x1 for ln in group),
            top=first.top,
            bottom=last.bottom,
            left_indent_pt=left_indent,
            space_before_pt=max(0.0, min(8.0, space_before * 0.65 * compact_scale)),
            space_after_pt=space_after,
            line_spacing_ratio=line_ratio,
            alignment=first.alignment,
            heading_level=heading_level,
            list_kind=list_kind,
            is_footnote=is_footnote,
            runs=final_runs,
            right_tab_pos_pt=first.right_tab_pos_pt if len(group) == 1 else None,
        )

    for idx_i in range(1, len(lines)):
        prev = buf_lines[-1]
        cur = lines[idx_i]
        vgap = cur.top - prev.bottom
        cur_list, _ = detect_list_prefix(cur.text)
        prev_is_short_heading = (
            prev.avg_size_pt >= median_body_size * 1.2 and len(prev.text) < 120
        )
        same_size = abs(cur.avg_size_pt - prev.avg_size_pt) <= 1.6
        indent_jump = abs(cur.x0 - buf_lines[0].x0) > 16.0 and cur_list is None
        para_break = (
            vgap > max(normal_gap * 1.55, prev.avg_size_pt * 0.72)
            or vgap < -4.0
            or cur_list is not None
            or prev_is_short_heading
            or prev.right_tab_pos_pt is not None
            or cur.right_tab_pos_pt is not None
            or not same_size
            or indent_jump
            or cur.alignment != buf_lines[0].alignment
        )

        if para_break:
            prev_gap = blocks[-1].space_after_pt if blocks else 0.0
            blocks.append(_flush(buf_lines, prev_gap * 0.2, max(vgap, 3.0)))
            buf_lines = [cur]
        else:
            buf_lines.append(cur)

    blocks.append(_flush(buf_lines, 0.0, 4.0))
    return blocks


def _flow_lines_from_ocr(
    ocr_lines: list[OcrLine],
    *,
    area_left: float,
    area_right: float,
) -> tuple[list[FlowLine], float]:
    if not ocr_lines:
        return ([], 11.0)

    heights = [max(8.0, (ln.y_max - ln.y_min) * 0.72) for ln in ocr_lines]
    median_sz = min(14.0, max(9.5, statistics.median(heights))) if heights else 11.0

    # Group OCR spans sharing baseline (~8pt) into readable horizontal lines
    buckets: list[list[OcrLine]] = []
    for span in ocr_lines:
        if buckets and abs(span.y_min - buckets[-1][0].y_min) <= 8.0:
            buckets[-1].append(span)
        else:
            buckets.append([span])

    lines: list[FlowLine] = []
    for bucket in buckets:
        bucket.sort(key=lambda s: s.x_min)
        text = " ".join(s.text for s in bucket).strip()
        if not text:
            continue
        x0 = min(s.x_min for s in bucket)
        x1 = max(s.x_max for s in bucket)
        y0 = min(s.y_min for s in bucket)
        y1 = max(s.y_max for s in bucket)
        est_sz = min(26.0, max(8.5, (y1 - y0) * 0.72))
        run = StyledTextRun(
            text=text,
            font_family="Calibri",
            font_size_pt=est_sz,
            bold=(est_sz >= median_sz * 1.28 and len(text) < 100),
        )
        lines.append(
            FlowLine(
                x0=x0,
                x1=x1,
                top=y0,
                bottom=y1,
                avg_size_pt=est_sz,
                text=text,
                runs=(run,),
                alignment=infer_paragraph_alignment(x0, x1, area_left, area_right),
            )
        )
    return (lines, median_sz)


def _populate_paragraph_block(
    p: docx.text.paragraph.Paragraph,
    block: ParagraphBlock,
    *,
    in_cell: bool = False,
    compact_scale: float = 1.0,
) -> None:
    p.alignment = block.alignment
    fmt = p.paragraph_format
    if (
        not in_cell
        and block.list_kind is None
        and block.left_indent_pt >= 8.0
        and block.alignment == WD_ALIGN_PARAGRAPH.LEFT
    ):
        fmt.left_indent = Pt(block.left_indent_pt)
    fmt.space_before = Pt(min(block.space_before_pt, 4.0) if in_cell else block.space_before_pt)
    fmt.space_after = Pt(min(block.space_after_pt, 4.0) if in_cell else block.space_after_pt)
    fmt.line_spacing = block.line_spacing_ratio
    if compact_scale < 0.96 and block.heading_level is not None:
        fmt.keep_with_next = False
    if block.right_tab_pos_pt is not None:
        fmt.tab_stops.add_tab_stop(Pt(block.right_tab_pos_pt), WD_TAB_ALIGNMENT.RIGHT)

    runs = list(block.runs)
    font_scale = max(0.86, compact_scale ** 0.45) if compact_scale < 0.96 else 1.0
    if block.is_footnote or font_scale < 1.0:
        runs = [
            StyledTextRun(
                text=r.text,
                font_family=r.font_family,
                font_size_pt=max(
                    6.5,
                    (min(r.font_size_pt, 9.0) if block.is_footnote else r.font_size_pt)
                    * font_scale,
                ),
                bold=r.bold,
                italic=r.italic,
                underline=r.underline,
                color_rgb=r.color_rgb,
                highlight_rgb=r.highlight_rgb,
                hyperlink_uri=r.hyperlink_uri,
                script_mode=r.script_mode,
                is_monospace=r.is_monospace,
            )
            for r in runs
        ]
    append_styled_runs(p, runs)


def _emit_paragraph_block(
    doc: docx.Document,
    block: ParagraphBlock,
    *,
    page_break_before: bool = False,
    compact_scale: float = 1.0,
) -> None:
    if block.heading_level == 1:
        p = doc.add_heading("", level=1)
    elif block.heading_level == 2:
        p = doc.add_heading("", level=2)
    elif block.list_kind == "bullet":
        p = doc.add_paragraph(style="List Bullet")
    elif block.list_kind == "number":
        p = doc.add_paragraph(style="List Number")
    else:
        p = doc.add_paragraph()

    if page_break_before:
        p.paragraph_format.page_break_before = True
    _populate_paragraph_block(p, block, in_cell=False, compact_scale=compact_scale)


def _emit_graphic(
    doc: docx.Document,
    graphic: ExtractedGraphic,
    *,
    max_content_width_pt: float,
    max_content_height_pt: float = 680.0,
    page_break_before: bool = False,
    compact_scale: float = 1.0,
) -> None:
    p = doc.add_paragraph()
    if page_break_before:
        p.paragraph_format.page_break_before = True
    p.paragraph_format.space_before = Pt(max(1.0, 4.0 * compact_scale))
    p.paragraph_format.space_after = Pt(max(1.0, 6.0 * compact_scale))
    target_w = min(max(graphic.width_pt, 24.0), max_content_width_pt)
    aspect = graphic.height_pt / max(graphic.width_pt, 1.0)
    effective_max_h = max_content_height_pt * (0.94 if compact_scale < 0.95 else 1.0)
    if target_w * aspect > effective_max_h:
        target_w = max(24.0, effective_max_h / max(aspect, 0.1))
    run = p.add_run()
    run.add_picture(str(graphic.image_path), width=Pt(target_w))


def _emit_side_by_side_row(
    doc: docx.Document,
    *,
    graphic: ExtractedGraphic,
    paragraphs: list[ParagraphBlock],
    graphic_on_right: bool,
    content_width_pt: float,
    max_content_height_pt: float,
) -> None:
    """Render side-by-side image and accompanying text cleanly via a borderless 2-column grid."""
    tbl = doc.add_table(rows=1, cols=2)
    tbl.alignment = WD_TABLE_ALIGNMENT.LEFT
    tbl.autofit = False

    gfx_col_w = min(max(graphic.width_pt + 12.0, 64.0), content_width_pt * 0.48)
    txt_col_w = max(100.0, content_width_pt - gfx_col_w)
    col_widths = (txt_col_w, gfx_col_w) if graphic_on_right else (gfx_col_w, txt_col_w)

    for c_i in (0, 1):
        configure_layout_grid_cell(tbl.cell(0, c_i), col_widths[c_i])

    gfx_cell = tbl.cell(0, 1 if graphic_on_right else 0)
    txt_cell = tbl.cell(0, 0 if graphic_on_right else 1)

    gp = gfx_cell.paragraphs[0]
    gp.alignment = WD_ALIGN_PARAGRAPH.RIGHT if graphic_on_right else WD_ALIGN_PARAGRAPH.LEFT
    gp.paragraph_format.space_before = Pt(2)
    gp.paragraph_format.space_after = Pt(2)
    gfx_w_limit = max(col_widths[1 if graphic_on_right else 0] - 12.0, 32.0)
    target_w = min(max(graphic.width_pt, 24.0), gfx_w_limit)
    aspect = graphic.height_pt / max(graphic.width_pt, 1.0)
    if target_w * aspect > max_content_height_pt:
        target_w = max(24.0, max_content_height_pt / max(aspect, 0.1))
    gp.add_run().add_picture(str(graphic.image_path), width=Pt(target_w))

    for p_idx, pb in enumerate(paragraphs):
        tp = txt_cell.paragraphs[0] if p_idx == 0 else txt_cell.add_paragraph()
        _populate_paragraph_block(tp, pb, in_cell=True)


def _configure_section_layout(
    section: docx.section.Section,
    profile: PageProfile,
    hf: DocumentHeaderFooterSummary,
    *,
    visual_fallback: bool = False,
    compact_scale: float = 1.0,
) -> float:
    """Apply PDF dimensions, orientation, margins, columns, and headers/footers to a section."""
    section.page_width = Pt(profile.width_pt)
    section.page_height = Pt(profile.height_pt)
    section.orientation = WD_ORIENT.LANDSCAPE if profile.is_landscape else WD_ORIENT.PORTRAIT

    if visual_fallback:
        left_m = 0.0
        right_m = 0.0
        top_m = 0.0
        bot_m = 0.0
    else:
        left_m = max(18.0, min(72.0, profile.margin_left))
        right_m = max(18.0, min(72.0, profile.width_pt - profile.margin_right))
        top_m = max(10.0, min(68.0, profile.margin_top * compact_scale))
        bot_m = max(10.0, min(68.0, (profile.height_pt - profile.margin_bottom) * compact_scale))

    section.left_margin = Pt(left_m)
    section.right_margin = Pt(right_m)
    section.top_margin = Pt(top_m)
    section.bottom_margin = Pt(bot_m)
    section.header_distance = Pt(10.0)
    section.footer_distance = Pt(10.0)

    if profile.column_count >= 2 and not visual_fallback:
        set_section_columns(section, profile.column_count, space_pt=20.0)

    if hf.header_text and not visual_fallback:
        hdr = section.header
        hdr.is_linked_to_previous = False
        hp = hdr.paragraphs[0]
        hp.alignment = WD_ALIGN_PARAGRAPH.LEFT
        run = hp.add_run(sanitize_xml_text(hf.header_text))
        run.font.size = Pt(9.0)

    if (hf.footer_text or hf.footer_has_page_number) and not visual_fallback:
        ftr = section.footer
        ftr.is_linked_to_previous = False
        fp = ftr.paragraphs[0]
        fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
        if hf.footer_has_page_number:
            r = fp.add_run("Page ")
            r.font.size = Pt(9.0)
            add_page_number_field(fp, font_size_pt=9.0)
        elif hf.footer_text:
            r = fp.add_run(sanitize_xml_text(hf.footer_text))
            r.font.size = Pt(9.0)

    return max(120.0, profile.width_pt - left_m - right_m)


def _is_chromatic_diagram_page(pdfium_doc: pdfium.PdfDocument, page_index: int) -> bool:
    """Detect colored diagrams/schematics/charts on 0-text pages before wasting time on OCR."""
    try:
        rendered = pdfium_doc[page_index].render(scale=1.0, rotation=0)
        pil_img = rendered.to_pil()
        try:
            rgba = pil_img.convert("RGBA")
            canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            canvas.alpha_composite(rgba)
            arr = np.asarray(canvas.convert("RGB"), dtype=np.int16)
        finally:
            pil_img.close()
    except Exception:
        return False
    chroma = arr.max(axis=2) - arr.min(axis=2)
    return float((chroma > 25).mean()) >= 0.03


def _emit_visual_fallback_page(
    doc: docx.Document,
    *,
    pdfium_doc: pdfium.PdfDocument,
    page_index: int,
    profile: PageProfile,
    scratch_dir: Path,
    seq: int,
    page_break_before: bool = False,
) -> bool:
    """Strategy B: render page on white canvas preserving exact size when diagram/unparseable."""
    try:
        rendered = pdfium_doc[page_index].render(scale=220.0 / 72.0, rotation=0)
        pil_img = rendered.to_pil()
        try:
            rgba = pil_img.convert("RGBA")
            canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            canvas.alpha_composite(rgba)
            out_path = scratch_dir / f"visual_fallback_p{page_index}_{seq}.png"
            canvas.convert("RGB").save(out_path, format="PNG", optimize=True)
        finally:
            pil_img.close()
    except Exception:
        return False

    p = doc.add_paragraph()
    if page_break_before:
        p.paragraph_format.page_break_before = True
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.0
    max_w = max(120.0, profile.width_pt - 1.0)
    max_h = max(120.0, profile.height_pt - 1.0)
    aspect = profile.height_pt / max(profile.width_pt, 1.0)
    target_w = min(max_w, max_h / max(aspect, 0.1))
    p.add_run().add_picture(str(out_path), width=Pt(target_w))
    return True


def _is_document_scan_image(image_path: Path) -> bool:
    """Fast 1ms check distinguishing monochrome text-scan sheets from photos, logos, or diagrams."""
    try:
        with Image.open(image_path) as im:
            thumb = im.convert("RGB").resize((96, 96), Image.Resampling.BILINEAR)
            arr = np.asarray(thumb, dtype=np.int16)
    except Exception:
        return False

    cmax = arr.max(axis=2)
    cmin = arr.min(axis=2)
    chroma = cmax - cmin
    bright = cmin >= 205
    neutral_paper = float(np.mean(bright & (chroma <= 32)))
    vivid_pixels = float(np.mean(chroma >= 45))
    return neutral_paper >= 0.68 and vivid_pixels <= 0.14


def _pair_side_by_side_elements(
    elements_ordered: list[tuple[float, int, str, Any]],
    *,
    content_width_pt: float,
    column_count: int,
) -> list[tuple[str, Any]]:
    """Pair compact left/right images with vertically aligned opposite-side paragraphs."""
    if column_count >= 2:
        return [(kind, payload) for _, _, kind, payload in elements_ordered]

    consumed_indices: set[int] = set()
    output_ops: list[tuple[str, Any]] = []

    for idx_e, (_, _, kind, payload) in enumerate(elements_ordered):
        if idx_e in consumed_indices:
            continue
        if kind != "g":
            output_ops.append((kind, payload))
            continue

        gfx: ExtractedGraphic = payload
        if gfx.width_pt > content_width_pt * 0.52 or gfx.height_pt > 420.0:
            output_ops.append(("g", gfx))
            continue

        g_x0, g_top, g_x1, g_bot = gfx.bbox
        g_h = max(g_bot - g_top, 1.0)
        paired_indices: list[int] = []
        paired_paras: list[ParagraphBlock] = []
        graphic_on_right: bool | None = None

        for j, (_, _, k2, p2) in enumerate(elements_ordered):
            if j in consumed_indices or j == idx_e or k2 != "p":
                continue
            pb: ParagraphBlock = p2
            # Must share meaningful vertical overlap with the graphic
            ov_top = max(g_top - 4.0, pb.top)
            ov_bot = min(g_bot + 4.0, pb.bottom)
            if ov_bot <= ov_top and not (pb.top >= g_top - 4.0 and pb.bottom <= g_bot + 4.0):
                continue
            if min(ov_bot - ov_top, g_h) < min(10.0, (pb.bottom - pb.top) * 0.4):
                continue
            if pb.x1 <= g_x0 - 8.0 and (graphic_on_right in (None, True)):
                graphic_on_right = True
                paired_indices.append(j)
                paired_paras.append(pb)
            elif pb.x0 >= g_x1 + 8.0 and (graphic_on_right in (None, False)):
                graphic_on_right = False
                paired_indices.append(j)
                paired_paras.append(pb)

        if paired_paras and graphic_on_right is not None:
            for pi in paired_indices:
                consumed_indices.add(pi)
            consumed_indices.add(idx_e)
            paired_paras.sort(key=lambda b: b.top)
            output_ops.append(
                (
                    "pair",
                    {
                        "graphic": gfx,
                        "paragraphs": paired_paras,
                        "graphic_on_right": graphic_on_right,
                    },
                )
            )
        else:
            consumed_indices.add(idx_e)
            output_ops.append(("g", gfx))

    return output_ops


async def build_docx_from_pdf(
    *,
    pdf_path: Path,
    ctx: ConverterContext,
    ocr_mode: str,
    max_ocr_pages: int,
    visual_fallback_pages: set[int] | None = None,
    compact_scale: float = 1.0,
    ocr_cache: dict[tuple[int, str], list[OcrLine]] | None = None,
) -> tuple[docx.Document, dict[str, Any]]:
    """Inspect a PDF and reconstruct an editable, layout-faithful Word Document."""
    doc = docx.Document()
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Calibri"
    normal_style.font.size = Pt(11)
    normal_style.paragraph_format.space_before = Pt(0)
    normal_style.paragraph_format.space_after = Pt(0)
    normal_style.paragraph_format.line_spacing = 1.0
    for style_name in ("Heading 1", "Heading 2", "List Bullet", "List Number"):
        if style_name in doc.styles:
            st = doc.styles[style_name]
            st.paragraph_format.space_before = Pt(2)
            st.paragraph_format.space_after = Pt(1)
            st.paragraph_format.line_spacing = 1.0

    ocr_pages_used = 0
    tables_count = 0
    images_count = 0
    strategies_used: set[str] = set()
    mixed_ocr_regions = 0
    visual_fallback_used: list[int] = []
    page_modes: dict[int, ReconstructionMode] = {}
    page_kinds: dict[int, PageKind] = {}
    forced_fallback = visual_fallback_pages or set()
    prev_visual_fallback = False

    with (
        pdfplumber.open(str(pdf_path)) as pdf,
        pikepdf.open(str(pdf_path)) as pike_pdf,
    ):
        total_pages = len(pdf.pages)
        pdfium_doc = pdfium.PdfDocument(str(pdf_path))
        try:
            await ctx.emit_progress("converting", "Analyzing PDF structure and fonts...", 14)
            profiles, hf = await asyncio.to_thread(inspect_pdf_document, pdf, ocr_mode=ocr_mode)
            seq_img = 0
            await ctx.emit_progress("converting", "Preparing page reconstruction...", 25)

            for idx, profile in enumerate(profiles):
                await ctx.check_cancelled()
                page_kinds[idx] = profile.page_kind
                use_visual_fallback = (
                    profile.page_kind in {"diagram_graphic", "digital_image_page"}
                    or idx in forced_fallback
                )
                strategies_used.add(profile.classification)
                page_start_pct = 26 + int((idx / max(total_pages, 1)) * 52)
                page_mid_pct = min(79, page_start_pct + max(2, 26 // max(total_pages, 1)))
                page_end_pct = min(80, 26 + int(((idx + 1) / max(total_pages, 1)) * 52))
                await ctx.emit_progress(
                    "converting",
                    f"Converting page {idx + 1} of {total_pages}...",
                    page_start_pct,
                )

                pending_page_break = False
                if idx == 0:
                    section = doc.sections[0]
                    content_width_pt = _configure_section_layout(
                        section,
                        profile,
                        hf,
                        visual_fallback=use_visual_fallback,
                        compact_scale=compact_scale,
                    )
                else:
                    prev_prof = profiles[idx - 1]
                    needs_new_section = (
                        abs(prev_prof.width_pt - profile.width_pt) > 8.0
                        or abs(prev_prof.height_pt - profile.height_pt) > 8.0
                        or prev_prof.is_landscape != profile.is_landscape
                        or prev_prof.column_count != profile.column_count
                        or prev_visual_fallback != use_visual_fallback
                    )
                    if needs_new_section:
                        section = doc.add_section(WD_SECTION.NEW_PAGE)
                        content_width_pt = _configure_section_layout(
                            section,
                            profile,
                            hf,
                            visual_fallback=use_visual_fallback,
                            compact_scale=compact_scale,
                        )
                    else:
                        pending_page_break = True
                        section = doc.sections[-1]
                        content_width_pt = max(
                            120.0,
                            float(section.page_width.pt)
                            - float(section.left_margin.pt)
                            - float(section.right_margin.pt),
                        )

                if use_visual_fallback:
                    ok = await asyncio.to_thread(
                        _emit_visual_fallback_page,
                        doc,
                        pdfium_doc=pdfium_doc,
                        page_index=idx,
                        profile=profile,
                        scratch_dir=ctx.sandbox.scratch_dir,
                        seq=seq_img,
                        page_break_before=pending_page_break,
                    )
                    seq_img += 1
                    if ok:
                        images_count += 1
                        visual_fallback_used.append(idx)
                        page_modes[idx] = "visual_fallback"
                        strategies_used.add("visual_fallback")
                        prev_visual_fallback = True
                        await ctx.emit_progress(
                            "converting",
                            f"Preserved visual page {idx + 1} of {total_pages}",
                            page_end_pct,
                        )
                        continue

                prev_visual_fallback = False

                if profile.classification == "scanned":
                    if _is_chromatic_diagram_page(pdfium_doc, idx):
                        if idx > 0 and not needs_new_section:
                            section = doc.add_section(WD_SECTION.NEW_PAGE)
                        _configure_section_layout(
                            section,
                            profile,
                            hf,
                            visual_fallback=True,
                            compact_scale=compact_scale,
                        )
                        ok = await asyncio.to_thread(
                            _emit_visual_fallback_page,
                            doc,
                            pdfium_doc=pdfium_doc,
                            page_index=idx,
                            profile=profile,
                            scratch_dir=ctx.sandbox.scratch_dir,
                            seq=seq_img,
                            page_break_before=False,
                        )
                        seq_img += 1
                        if ok:
                            images_count += 1
                            visual_fallback_used.append(idx)
                            page_modes[idx] = "visual_fallback"
                            page_kinds[idx] = "diagram_graphic"
                            strategies_used.add("visual_fallback")
                            prev_visual_fallback = True
                            await ctx.emit_progress(
                                "converting",
                                f"Preserved diagram page {idx + 1} of {total_pages}",
                                page_end_pct,
                            )
                            continue

                    ocr_pages_used += 1
                    if ocr_pages_used > max_ocr_pages:
                        raise PermanentJobError(
                            "OCR_PAGE_LIMIT_EXCEEDED",
                            f"OCR processing is limited to {max_ocr_pages} scanned pages per job.",
                        )
                    await ctx.emit_progress(
                        "converting",
                        f"Scanning page {idx + 1} of {total_pages}...",
                        page_mid_pct,
                    )
                    cache_key = (idx, "full")
                    if ocr_cache is not None and cache_key in ocr_cache:
                        ocr_lines = ocr_cache[cache_key]
                    else:
                        ocr_dpi = 175 if total_pages >= 4 else 220
                        ocr_lines, _, _ = await asyncio.to_thread(
                            ocr_pdf_page_with_geometry, pdf_path, idx, dpi=ocr_dpi
                        )
                        if ocr_cache is not None:
                            ocr_cache[cache_key] = ocr_lines
                    ocr_tables, consumed = extract_table_from_ocr_lines(ocr_lines, profile.width_pt)
                    words = [w for ln in ocr_lines for w in ln.text.split() if w.strip()]
                    total_chars = sum(len(w) for w in words)
                    avg_wlen = (total_chars / max(len(words), 1)) if words else 0.0
                    is_fragmented_diagram = (
                        len(ocr_lines) == 0
                        or total_chars < 8
                        or (len(ocr_lines) <= 8 and avg_wlen <= 2.3 and len(ocr_tables) == 0)
                    )
                    if is_fragmented_diagram:
                        if idx > 0:
                            section = doc.add_section(WD_SECTION.NEW_PAGE)
                        _configure_section_layout(
                            section,
                            profile,
                            hf,
                            visual_fallback=True,
                            compact_scale=compact_scale,
                        )
                        ok = await asyncio.to_thread(
                            _emit_visual_fallback_page,
                            doc,
                            pdfium_doc=pdfium_doc,
                            page_index=idx,
                            profile=profile,
                            scratch_dir=ctx.sandbox.scratch_dir,
                            seq=seq_img,
                            page_break_before=False,
                        )
                        seq_img += 1
                        if ok:
                            images_count += 1
                            visual_fallback_used.append(idx)
                            page_modes[idx] = "visual_fallback"
                            strategies_used.add("visual_fallback")
                            prev_visual_fallback = True
                            await ctx.emit_progress(
                                "converting",
                                f"Preserved diagram page {idx + 1} of {total_pages}",
                                page_end_pct,
                            )
                            continue

                    tables_count += len(ocr_tables)
                    remaining_ocr = [ln for i_o, ln in enumerate(ocr_lines) if i_o not in consumed]
                    flow_lines, median_sz = _flow_lines_from_ocr(
                        remaining_ocr,
                        area_left=profile.margin_left,
                        area_right=profile.margin_right,
                    )
                    paragraphs = _group_lines_into_paragraphs(
                        flow_lines,
                        area_left=profile.margin_left,
                        median_body_size=median_sz,
                        page_height_pt=profile.height_pt,
                        compact_scale=compact_scale,
                    )

                    elements: list[tuple[float, str, Any]] = [
                        (p.top, "p", p) for p in paragraphs
                    ] + [(t.bbox[1], "t", t) for t in ocr_tables]
                    elements.sort(key=lambda item: item[0])

                    for op_i, (_, kind, payload) in enumerate(elements):
                        brk = pending_page_break and op_i == 0
                        if kind == "p":
                            _emit_paragraph_block(
                                doc,
                                payload,
                                page_break_before=brk,
                                compact_scale=compact_scale,
                            )
                        else:
                            render_table_into_docx(
                                doc,
                                payload,
                                max_content_width_pt=content_width_pt,
                                page_break_before=brk,
                                compact_scale=compact_scale,
                            )
                    page_modes[idx] = "native_editable"
                    await ctx.emit_progress(
                        "converting",
                        f"Converted page {idx + 1} of {total_pages}",
                        page_end_pct,
                    )
                    continue

                # Digital or Mixed page reconstruction
                plumber_page = pdf.pages[idx]
                pike_page = pike_pdf.pages[idx]
                underlines = _extract_underline_segments(plumber_page)
                hyperlinks = _extract_hyperlink_boxes(plumber_page)
                rects = plumber_page.rects or []

                tables = extract_page_tables(
                    plumber_page,
                    underline_segments=underlines,
                    hyperlink_boxes=hyperlinks,
                    allow_borderless=(profile.column_count < 2 and not profile.is_fixed_slide),
                )
                tables_count += len(tables)

                graphics, seq_img = extract_page_graphics(
                    page=plumber_page,
                    pike_page=pike_page,
                    pdfium_doc=pdfium_doc,
                    page_index=idx,
                    tables=tables,
                    scratch_dir=ctx.sandbox.scratch_dir,
                    seq_start=seq_img,
                )
                await ctx.emit_progress(
                    "converting",
                    f"Formatting page {idx + 1} of {total_pages}...",
                    page_mid_pct,
                )

                excluded_boxes: list[tuple[float, float, float, float]] = [t.bbox for t in tables]
                diagram_boxes = [g.bbox for g in graphics if g.is_diagram_fallback]
                excluded_boxes.extend(diagram_boxes)

                # For mixed pages, OCR uncovered neutral scan sheets; keep photos/diagrams/logos
                ocr_mixed_items: list[tuple[float, ParagraphBlock]] = []
                keep_graphics: list[ExtractedGraphic] = []
                uncovered_set = set(profile.uncovered_image_bboxes)
                for g in graphics:
                    matched_uncovered = next(
                        (
                            ub
                            for ub in uncovered_set
                            if abs(ub[0] - g.bbox[0]) < 8.0 and abs(ub[1] - g.bbox[1]) < 8.0
                        ),
                        None,
                    )
                    if (
                        profile.classification == "mixed"
                        and matched_uncovered is not None
                        and _is_document_scan_image(g.image_path)
                    ):
                        if ocr_pages_used >= max_ocr_pages:
                            keep_graphics.append(g)
                            continue
                        ocr_pages_used += 1
                        region_lines, _, _ = ocr_pdf_page_with_geometry(
                            pdf_path, idx, dpi=220, crop_bbox_pt=matched_uncovered
                        )
                        recognized_chars = sum(len(ln.text.strip()) for ln in region_lines)
                        if len(region_lines) >= 1 and recognized_chars >= 8:
                            mixed_ocr_regions += 1
                            r_flow, r_med = _flow_lines_from_ocr(
                                region_lines,
                                area_left=matched_uncovered[0],
                                area_right=matched_uncovered[2],
                            )
                            r_paras = _group_lines_into_paragraphs(
                                r_flow,
                                area_left=matched_uncovered[0],
                                median_body_size=r_med,
                                page_height_pt=profile.height_pt,
                                compact_scale=compact_scale,
                            )
                            for rp in r_paras:
                                ocr_mixed_items.append((rp.top, rp))
                            continue
                    keep_graphics.append(g)

                images_count += len(keep_graphics)

                flow_lines = _build_flow_lines_from_chars(
                    chars=plumber_page.chars or [],
                    excluded_boxes=excluded_boxes,
                    underline_segments=underlines,
                    hyperlink_boxes=hyperlinks,
                    rects=rects,
                    header_cutoff_y=hf.header_cutoff_y,
                    footer_cutoff_y=hf.footer_cutoff_y,
                    area_left=profile.margin_left,
                    area_right=profile.margin_right,
                    column_gutter_x=(
                        profile.column_gutter_x if profile.column_count >= 2 else None
                    ),
                )

                all_sizes = [ln.avg_size_pt for ln in flow_lines]
                median_sz = statistics.median(all_sizes) if all_sizes else 11.0

                col_bands = _split_columns_reading_order(flow_lines, profile)
                elements_ordered: list[tuple[float, int, str, Any]] = []

                if profile.column_count >= 2:
                    # Emit column bands left->right; keep each column contiguous
                    for b_idx, (band_lines, b_left, _) in enumerate(col_bands):
                        band_paras = _group_lines_into_paragraphs(
                            band_lines,
                            area_left=b_left,
                            median_body_size=median_sz,
                            page_height_pt=profile.height_pt,
                            compact_scale=compact_scale,
                        )
                        if not band_paras:
                            continue
                        is_spanning_band = b_idx == 0 and any(
                            ln.x0 < (profile.column_gutter_x or 0.0) - 12.0
                            and ln.x1 > (profile.column_gutter_x or 0.0) + 12.0
                            for ln in band_lines
                        )
                        if is_spanning_band:
                            for p_i, pb in enumerate(band_paras):
                                elements_ordered.append((pb.top, p_i, "p", pb))
                        else:
                            band_anchor = band_paras[0].top + b_idx * 0.1
                            for p_i, pb in enumerate(band_paras):
                                elements_ordered.append((band_anchor, p_i, "p", pb))
                else:
                    paras = _group_lines_into_paragraphs(
                        flow_lines,
                        area_left=profile.margin_left,
                        median_body_size=median_sz,
                        page_height_pt=profile.height_pt,
                        compact_scale=compact_scale,
                    )
                    for p_i, pb in enumerate(paras):
                        elements_ordered.append((pb.top, p_i, "p", pb))

                for m_i, (m_top, mp) in enumerate(ocr_mixed_items):
                    elements_ordered.append((m_top, 1000 + m_i, "p", mp))
                for t_i, tbl in enumerate(tables):
                    elements_ordered.append((tbl.bbox[1], 2000 + t_i, "t", tbl))
                for g_i, gfx in enumerate(keep_graphics):
                    elements_ordered.append((gfx.bbox[1], 3000 + g_i, "g", gfx))

                elements_ordered.sort(key=lambda item: (item[0], item[1]))
                paired_ops = _pair_side_by_side_elements(
                    elements_ordered,
                    content_width_pt=content_width_pt,
                    column_count=profile.column_count,
                )
                content_height_pt = max(
                    160.0, profile.height_pt - (112.0 if compact_scale < 0.95 else 140.0)
                )

                has_cell_imgs = any(
                    c.embedded_image_bboxes for t in tables for r in t.rows for c in r
                )
                tbl_pdfium_page = pdfium_doc[idx] if has_cell_imgs else None
                try:
                    if not paired_ops and pending_page_break:
                        spacer = doc.add_paragraph()
                        spacer.paragraph_format.page_break_before = True
                    for op_i, (kind, payload) in enumerate(paired_ops):
                        brk = pending_page_break and op_i == 0
                        if kind == "p":
                            _emit_paragraph_block(
                                doc,
                                payload,
                                page_break_before=brk,
                                compact_scale=compact_scale,
                            )
                        elif kind == "t":
                            emb = render_table_into_docx(
                                doc,
                                payload,
                                max_content_width_pt=content_width_pt,
                                page_break_before=brk,
                                pdfium_page=tbl_pdfium_page,
                                page_size_pt=(profile.width_pt, profile.height_pt),
                                scratch_dir=ctx.sandbox.scratch_dir,
                                compact_scale=compact_scale,
                                seq_start=seq_img,
                            )
                            images_count += emb
                            seq_img += emb
                        elif kind == "g":
                            _emit_graphic(
                                doc,
                                payload,
                                max_content_width_pt=content_width_pt,
                                max_content_height_pt=content_height_pt,
                                page_break_before=brk,
                                compact_scale=compact_scale,
                            )
                        elif kind == "pair":
                            if brk:
                                doc.add_page_break()
                            _emit_side_by_side_row(
                                doc,
                                graphic=payload["graphic"],
                                paragraphs=payload["paragraphs"],
                                graphic_on_right=payload["graphic_on_right"],
                                content_width_pt=content_width_pt,
                                max_content_height_pt=content_height_pt,
                            )
                finally:
                    if tbl_pdfium_page is not None:
                        tbl_pdfium_page.close()

                has_hybrid_diagram = any(g.is_diagram_fallback for g in keep_graphics)
                page_modes[idx] = (
                    "hybrid_editable_plus_diagrams"
                    if (has_hybrid_diagram or mixed_ocr_regions > 0)
                    else "native_editable"
                )
                if hasattr(plumber_page, "flush_cache"):
                    plumber_page.flush_cache()
                if (idx + 1) % 15 == 0:
                    gc.collect()

                await ctx.emit_progress(
                    "converting",
                    f"Converted page {idx + 1} of {total_pages}",
                    page_end_pct,
                )
        finally:
            pdfium_doc.close()

    metadata = {
        "pages": total_pages,
        "ocrPagesUsed": ocr_pages_used,
        "ocrMode": ocr_mode,
        "tablesCount": tables_count,
        "imagesCount": images_count,
        "mixedOcrRegions": mixed_ocr_regions,
        "visualFallbackPages": visual_fallback_used,
        "pageModes": {str(k): v for k, v in page_modes.items()},
        "pageKinds": {str(k): v for k, v in page_kinds.items()},
        "strategiesUsed": sorted(strategies_used),
    }
    return (doc, metadata)
