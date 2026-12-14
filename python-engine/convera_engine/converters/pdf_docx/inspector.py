"""Intelligent PDF analyzer: classifies pages into flows, slides, tables, columns, scans."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

import pdfplumber

from convera_engine.converters.pdf_docx.ir import PageKind

PageClassification = Literal["digital", "scanned", "mixed"]

DIGIT_RUN_RE = re.compile(r"\d+")
_CID_TOKEN_RE = re.compile(r"\(cid:\d+\)")


def _has_broken_font_encoding(words: list[dict[str, Any]]) -> bool:
    """Detect missing/corrupt ToUnicode CMaps (e.g. (cid:16) tokens or control chars)."""
    if not words:
        return False
    cid_words = 0
    bad_char_words = 0
    sample = words[:250]
    for w in sample:
        txt = str(w.get("text") or "")
        if _CID_TOKEN_RE.search(txt):
            cid_words += 1
        elif any((ord(ch) < 32 and ch not in "\t\n\r") or ch == "\ufffd" for ch in txt):
            bad_char_words += 1
    total_bad = cid_words + bad_char_words
    return total_bad >= 4 or (total_bad / max(len(sample), 1)) >= 0.12


@dataclass(frozen=True, slots=True)
class PageProfile:
    """Structural characteristics detected for a single PDF page before conversion."""

    page_index: int
    width_pt: float
    height_pt: float
    rotation: int
    is_landscape: bool
    classification: PageClassification
    page_kind: PageKind
    char_count: int
    word_count: int
    image_coverage_ratio: float
    uncovered_image_bboxes: tuple[tuple[float, float, float, float], ...]
    margin_left: float
    margin_right: float
    margin_top: float
    margin_bottom: float
    column_count: int
    column_gutter_x: float | None
    has_horizontal_rules: bool = False
    is_fixed_slide: bool = False
    modal_font_size_pt: float = 11.0


@dataclass(frozen=True, slots=True)
class DocumentHeaderFooterSummary:
    """Repeated top/bottom header and footer bands detected across multi-page PDFs."""

    header_text: str | None
    footer_text: str | None
    footer_has_page_number: bool
    header_cutoff_y: float
    footer_cutoff_y: float


def _bbox_overlap_area(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    ix0 = max(a[0], b[0])
    iy0 = max(a[1], b[1])
    ix1 = min(a[2], b[2])
    iy1 = min(a[3], b[3])
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def _detect_columns(
    words: list[dict[str, object]],
    page_w: float,
    margin_left: float,
    margin_right: float,
    *,
    is_fixed_slide: bool = False,
) -> tuple[int, float | None]:
    """Detect clean two-column running prose using horizontal gap & Y-row concurrency."""
    body_w = max(margin_right - margin_left, 1.0)
    if is_fixed_slide or len(words) < 20 or body_w < 260.0:
        return (1, None)

    mid_lo = margin_left + body_w * 0.36
    mid_hi = margin_left + body_w * 0.64

    rows: dict[int, list[tuple[float, float, str]]] = {}
    for w in words:
        top = float(w.get("top", 0.0))  # type: ignore[arg-type]
        x0 = float(w.get("x0", 0.0))  # type: ignore[arg-type]
        x1 = float(w.get("x1", 0.0))  # type: ignore[arg-type]
        txt = str(w.get("text", "")).strip()
        if not txt or x1 - x0 <= 0 or x1 - x0 > body_w * 0.58:
            continue
        rows.setdefault(int(round(top / 14.0)), []).append((x0, x1, txt))

    dual_side_rows = 0
    best_gutter_candidates: list[float] = []
    for spans in rows.values():
        spans.sort()
        left_spans = [s for s in spans if s[1] <= mid_hi]
        right_spans = [s for s in spans if s[0] >= mid_lo]
        if not left_spans or not right_spans:
            continue
        if len(left_spans) < 2 or len(right_spans) < 2:
            continue
        max_left = max(s[1] for s in left_spans)
        min_right = min(s[0] for s in right_spans)
        gutter = min_right - max_left
        if 10.0 <= gutter <= 140.0 and mid_lo <= (max_left + min_right) / 2.0 <= mid_hi:
            dual_side_rows += 1
            best_gutter_candidates.append((max_left + min_right) / 2.0)

    if dual_side_rows >= 4:
        gutter_x = sum(best_gutter_candidates) / len(best_gutter_candidates)
        consistent = sum(1 for gx in best_gutter_candidates if abs(gx - gutter_x) <= 28.0)
        if consistent >= 4:
            return (2, gutter_x)
    return (1, None)


def _normalize_band_text(raw: str) -> str:
    collapsed = " ".join(raw.split()).strip()
    return DIGIT_RUN_RE.sub("#", collapsed)


def _detect_repeated_headers_footers(
    page_line_samples: list[tuple[float, list[dict[str, object]]]],
) -> DocumentHeaderFooterSummary:
    """Detect repeated header/footer text appearing consistently in top/bottom bands."""
    if len(page_line_samples) < 2:
        return DocumentHeaderFooterSummary(None, None, False, 0.0, 1e9)

    top_counts: dict[str, list[tuple[str, float]]] = {}
    bot_counts: dict[str, list[tuple[str, float]]] = {}
    page_heights: list[float] = []

    for page_h, lines in page_line_samples:
        page_heights.append(page_h)
        top_limit = min(78.0, page_h * 0.11)
        bot_limit = max(page_h - 78.0, page_h * 0.89)

        seen_top_keys: set[str] = set()
        seen_bot_keys: set[str] = set()

        for line in lines:
            txt = str(line.get("text", "")).strip()
            if not txt or len(txt) > 100:
                continue
            y_top = float(line.get("top", 0.0))  # type: ignore[arg-type]
            y_bot = float(line.get("bottom", y_top))  # type: ignore[arg-type]
            norm = _normalize_band_text(txt)
            if not norm:
                continue
            if y_top <= top_limit and norm not in seen_top_keys:
                seen_top_keys.add(norm)
                top_counts.setdefault(norm, []).append((txt, y_bot))
            elif y_bot >= bot_limit and norm not in seen_bot_keys:
                seen_bot_keys.add(norm)
                bot_counts.setdefault(norm, []).append((txt, y_top))

    min_hits = max(2, (len(page_line_samples) + 1) // 2)
    header_text: str | None = None
    header_cutoff_y = 0.0
    for _norm, occurrences in top_counts.items():
        if len(occurrences) >= min_hits:
            header_text = occurrences[0][0]
            header_cutoff_y = max(y for _, y in occurrences) + 4.0
            break

    footer_text: str | None = None
    footer_has_page_num = False
    footer_cutoff_y = min(page_heights) if page_heights else 1e9
    for norm, occurrences in bot_counts.items():
        if len(occurrences) >= min_hits:
            sample = occurrences[0][0]
            footer_text = sample
            footer_has_page_num = "#" in norm and (
                "page" in norm.lower() or norm.strip() == "#" or "/#" in norm
            )
            footer_cutoff_y = min(y for _, y in occurrences) - 4.0
            break

    return DocumentHeaderFooterSummary(
        header_text=header_text,
        footer_text=footer_text,
        footer_has_page_number=footer_has_page_num,
        header_cutoff_y=header_cutoff_y,
        footer_cutoff_y=footer_cutoff_y,
    )


def _is_slide_like_page(
    *,
    page_w: float,
    page_h: float,
    word_count: int,
    modal_size: float,
    rects: list[dict[str, object]],
    images: list[dict[str, object]],
) -> bool:
    """Detect PowerPoint-exported slide pages framed by slide canvas boxes or sparse large type."""
    if (word_count == 0 or images) and page_w > page_h and word_count <= 95 and modal_size >= 13.0:
        return True
    has_slide_frame = False
    for r in rects:
        rw = float(r.get("x1", 0.0)) - float(r.get("x0", 0.0))  # type: ignore[arg-type]
        rh = float(r.get("bottom", 0.0)) - float(r.get("top", 0.0))  # type: ignore[arg-type]
        # Landscape slide canvas embedded on portrait sheet (e.g. 360x270 slide in 612x792)
        if rw >= page_w * 0.45 and rh >= page_h * 0.28 and 1.1 <= (rw / max(rh, 1.0)) <= 1.9:
            has_slide_frame = True
            break
    if has_slide_frame and word_count <= 230:
        return True
    return bool(page_w > page_h and 4 <= word_count <= 160 and modal_size >= 12.0)


def inspect_pdf_document(
    pdf: pdfplumber.PDF,
    *,
    ocr_mode: str = "auto",
) -> tuple[list[PageProfile], DocumentHeaderFooterSummary]:
    """Analyze every page of an open PDF to choose optimal reconstruction strategies."""
    profiles: list[PageProfile] = []
    line_samples: list[tuple[float, list[dict[str, object]]]] = []

    for idx, page in enumerate(pdf.pages):
        page_w = float(page.width)
        page_h = float(page.height)
        page_area = max(page_w * page_h, 1.0)
        rotation = int(getattr(page, "rotation", 0) or 0)

        chars = page.chars or []
        words = page.extract_words() or []
        lines = page.extract_text_lines(layout=False) or []
        images = page.images or []
        rects = page.rects or []
        p_lines = page.lines or []
        p_curves = page.curves or []
        line_samples.append((page_h, lines))

        non_ws_chars = [c for c in chars if str(c.get("text", "")).strip()]
        char_count = len(non_ws_chars)
        word_count = len(words)

        sizes = [
            round(float(c.get("size", 11.0) or 11.0), 1)
            for c in non_ws_chars[:300]
            if c.get("size")
        ]
        modal_sz = max(set(sizes), key=sizes.count) if sizes else 11.0

        word_bboxes = [
            (
                float(w["x0"]),
                float(w["top"]),
                float(w["x1"]),
                float(w["bottom"]),
            )
            for w in words
        ]

        total_img_area = 0.0
        uncovered_images: list[tuple[float, float, float, float]] = []
        for img in images:
            ix0 = max(0.0, float(img.get("x0", 0.0)))
            itop = max(0.0, float(img.get("top", 0.0)))
            ix1 = min(page_w, float(img.get("x1", 0.0)))
            ibot = min(page_h, float(img.get("bottom", 0.0)))
            iw = ix1 - ix0
            ih = ibot - itop
            if iw <= 16.0 or ih <= 16.0:
                continue
            area = iw * ih
            total_img_area += area
            covered_area = sum(
                _bbox_overlap_area((ix0, itop, ix1, ibot), wb)
                for wb in word_bboxes
                if wb[3] >= itop and wb[1] <= ibot
            )
            if (
                area / page_area >= 0.08
                and covered_area < area * 0.03
                and iw >= 120.0
                and ih >= 80.0
            ):
                uncovered_images.append((ix0, itop, ix1, ibot))

        img_ratio = min(1.0, total_img_area / page_area)

        h_rules_count = sum(
            1
            for ln in p_lines
            if abs(float(ln.get("bottom", 0.0)) - float(ln.get("top", 0.0))) <= 2.5
            and (float(ln.get("x1", 0.0)) - float(ln.get("x0", 0.0))) >= page_w * 0.35
        )
        has_horizontal_rules = h_rules_count >= 3

        is_fixed_slide = _is_slide_like_page(
            page_w=page_w,
            page_h=page_h,
            word_count=word_count,
            modal_size=modal_sz,
            rects=rects,  # type: ignore[arg-type]
            images=images,  # type: ignore[arg-type]
        )

        if words:
            raw_left = min(float(w["x0"]) for w in words)
            raw_right = max(float(w["x1"]) for w in words)
            raw_top = min(float(w["top"]) for w in words)
            raw_bot = max(float(w["bottom"]) for w in words)
            m_left = max(14.0, min(90.0, raw_left))
            m_right = max(m_left + 120.0, min(page_w - 14.0, raw_right))
            m_top = max(16.0, min(86.0, raw_top))
            m_bottom = max(m_top + 120.0, min(page_h - 16.0, raw_bot))
        else:
            m_left = 48.0
            m_right = max(page_w - 48.0, m_left + 100.0)
            m_top = 48.0
            m_bottom = max(page_h - 48.0, m_top + 100.0)

        col_count, gutter_x = _detect_columns(
            words,  # type: ignore[arg-type]
            page_w,
            m_left,
            m_right,
            is_fixed_slide=is_fixed_slide,
        )

        if ocr_mode == "force":
            classification: PageClassification = "scanned"
            page_kind: PageKind = "scanned_text"
        elif ocr_mode == "off":
            classification = "digital"
            if col_count >= 2:
                page_kind = "multi_column"
            elif has_horizontal_rules:
                page_kind = "table_heavy"
            elif is_fixed_slide:
                page_kind = "digital_fixed_slide"
            else:
                page_kind = "digital_flow"
        else:
            if char_count < 20 or word_count < 4 or _has_broken_font_encoding(words):  # type: ignore[arg-type]
                classification = "scanned"
                # Pure vector/curve drawing with minimal digital text -> Strategy B diagram fallback
                page_kind = (
                    "diagram_graphic"
                    if (len(p_curves) >= 25 and not _has_broken_font_encoding(words))  # type: ignore[arg-type]
                    else "scanned_text"
                )
            elif uncovered_images and img_ratio >= 0.14:
                classification = "mixed"
                page_kind = "mixed_hybrid"
            else:
                classification = "digital"
                if col_count >= 2:
                    page_kind = "multi_column"
                elif has_horizontal_rules:
                    page_kind = "table_heavy"
                elif is_fixed_slide:
                    page_kind = "digital_fixed_slide"
                else:
                    page_kind = "digital_flow"

        profiles.append(
            PageProfile(
                page_index=idx,
                width_pt=page_w,
                height_pt=page_h,
                rotation=rotation,
                is_landscape=page_w > page_h,
                classification=classification,
                page_kind=page_kind,
                char_count=char_count,
                word_count=word_count,
                image_coverage_ratio=img_ratio,
                uncovered_image_bboxes=tuple(uncovered_images),
                margin_left=m_left,
                margin_right=m_right,
                margin_top=m_top,
                margin_bottom=m_bottom,
                column_count=col_count,
                column_gutter_x=gutter_x,
                has_horizontal_rules=has_horizontal_rules,
                is_fixed_slide=is_fixed_slide,
                modal_font_size_pt=modal_sz,
            )
        )

    _reclassify_cover_pages(profiles, ocr_mode)
    return profiles, _detect_repeated_headers_footers(line_samples)


def _reclassify_cover_pages(profiles: list[PageProfile], ocr_mode: str) -> None:
    """Reclassify front/back cover artwork pages in predominantly digital books."""
    if ocr_mode == "force" or len(profiles) < 2:
        return
    digital_count = sum(1 for p in profiles if p.classification == "digital")
    if digital_count < 1 or (digital_count / len(profiles)) < 0.60:
        return
    cover_indices = {0}
    if len(profiles) >= 3:
        cover_indices.add(len(profiles) - 1)
    for idx in cover_indices:
        prof = profiles[idx]
        if (
            prof.page_kind == "scanned_text"
            and prof.char_count < 20
            and prof.image_coverage_ratio >= 0.45
        ):
            profiles[idx] = PageProfile(
                page_index=prof.page_index,
                width_pt=prof.width_pt,
                height_pt=prof.height_pt,
                rotation=prof.rotation,
                is_landscape=prof.is_landscape,
                classification="digital",
                page_kind="digital_image_page",
                char_count=prof.char_count,
                word_count=prof.word_count,
                image_coverage_ratio=prof.image_coverage_ratio,
                uncovered_image_bboxes=prof.uncovered_image_bboxes,
                margin_left=prof.margin_left,
                margin_right=prof.margin_right,
                margin_top=prof.margin_top,
                margin_bottom=prof.margin_bottom,
                column_count=prof.column_count,
                column_gutter_x=prof.column_gutter_x,
                has_horizontal_rules=prof.has_horizontal_rules,
                is_fixed_slide=prof.is_fixed_slide,
                modal_font_size_pt=prof.modal_font_size_pt,
            )


def inspect_pdf_path(
    pdf_path: object, *, ocr_mode: str = "auto"
) -> tuple[list[PageProfile], DocumentHeaderFooterSummary]:
    """Fast PDF inspection using PyMuPDF for large PDFs (>15 pages) and pdfplumber otherwise."""
    try:
        import pymupdf

        doc = pymupdf.open(str(pdf_path))
        page_count = len(doc)
        if page_count <= 15:
            doc.close()
        else:
            profiles: list[PageProfile] = []
            line_samples: list[tuple[int, float, list[tuple[float, str]]]] = []
            try:
                for idx in range(page_count):
                    page = doc[idx]
                    rect = page.rect
                    page_w = max(float(rect.width or 595.0), 1.0)
                    page_h = max(float(rect.height or 842.0), 1.0)
                    page_area = page_w * page_h
                    rotation = int(page.rotation or 0)

                    words_raw = page.get_text("words") or []
                    words = [
                        {
                            "x0": float(w[0]),
                            "top": float(w[1]),
                            "x1": float(w[2]),
                            "bottom": float(w[3]),
                            "text": str(w[4]),
                        }
                        for w in words_raw
                        if str(w[4]).strip()
                    ]
                    word_count = len(words)
                    char_count = sum(len(str(w["text"])) for w in words)

                    # Group words into approximate lines for header/footer detection
                    lines_by_y: dict[int, list[str]] = {}
                    for w in words:
                        y_key = int(round(float(w["top"]) / 4.0))
                        lines_by_y.setdefault(y_key, []).append(str(w["text"]))
                    line_samples.append(
                        (
                            idx,
                            page_h,
                            [(y * 4.0, " ".join(toks)) for y, toks in lines_by_y.items()],
                        )
                    )

                    img_infos = page.get_image_info(xrefs=False) or []
                    total_img_area = 0.0
                    uncovered: list[tuple[float, float, float, float]] = []
                    for info in img_infos:
                        bbox = info.get("bbox")
                        if not bbox:
                            continue
                        ix0 = max(0.0, float(bbox[0]))
                        itop = max(0.0, float(bbox[1]))
                        ix1 = min(page_w, float(bbox[2]))
                        ibot = min(page_h, float(bbox[3]))
                        iw, ih = ix1 - ix0, ibot - itop
                        if iw <= 16.0 or ih <= 16.0:
                            continue
                        area = iw * ih
                        total_img_area += area
                        if area / page_area >= 0.08 and iw >= 120.0 and ih >= 80.0:
                            uncovered.append((ix0, itop, ix1, ibot))
                    img_ratio = min(1.0, total_img_area / page_area)

                    if words:
                        m_left = max(14.0, min(90.0, min(float(w["x0"]) for w in words)))
                        m_right = max(
                            m_left + 120.0, min(page_w - 14.0, max(float(w["x1"]) for w in words))
                        )
                        m_top = max(16.0, min(86.0, min(float(w["top"]) for w in words)))
                        m_bottom = max(
                            m_top + 120.0,
                            min(page_h - 16.0, max(float(w["bottom"]) for w in words)),
                        )
                    else:
                        m_left, m_right = 48.0, max(page_w - 48.0, 148.0)
                        m_top, m_bottom = 48.0, max(page_h - 48.0, 148.0)

                    is_fixed_slide = (
                        page_w > page_h * 1.12 and word_count <= 210
                    )
                    col_count, gutter_x = _detect_columns(
                        words, page_w, m_left, m_right, is_fixed_slide=is_fixed_slide
                    )
                    broken_font = _has_broken_font_encoding(words)

                    if ocr_mode == "force":
                        cls: PageClassification = "scanned"
                        pk: PageKind = "scanned_text"
                    elif ocr_mode == "off":
                        cls = "digital"
                        pk = (
                            "multi_column"
                            if col_count >= 2
                            else ("digital_fixed_slide" if is_fixed_slide else "digital_flow")
                        )
                    elif char_count < 20 or word_count < 4 or broken_font:
                        cls = "scanned"
                        pk = "scanned_text"
                    elif uncovered and img_ratio >= 0.14:
                        cls = "mixed"
                        pk = "mixed_hybrid"
                    else:
                        cls = "digital"
                        pk = (
                            "multi_column"
                            if col_count >= 2
                            else ("digital_fixed_slide" if is_fixed_slide else "digital_flow")
                        )

                    profiles.append(
                        PageProfile(
                            page_index=idx,
                            width_pt=page_w,
                            height_pt=page_h,
                            rotation=rotation,
                            is_landscape=page_w > page_h,
                            classification=cls,
                            page_kind=pk,
                            char_count=char_count,
                            word_count=word_count,
                            image_coverage_ratio=img_ratio,
                            uncovered_image_bboxes=tuple(uncovered),
                            margin_left=m_left,
                            margin_right=m_right,
                            margin_top=m_top,
                            margin_bottom=m_bottom,
                            column_count=col_count,
                            column_gutter_x=gutter_x,
                            has_horizontal_rules=False,
                            is_fixed_slide=is_fixed_slide,
                            modal_font_size_pt=11.0,
                        )
                    )
                _reclassify_cover_pages(profiles, ocr_mode)
                return profiles, _detect_repeated_headers_footers(line_samples)
            finally:
                doc.close()
    except Exception:
        pass

    with pdfplumber.open(str(pdf_path)) as pdf:
        return inspect_pdf_document(pdf, ocr_mode=ocr_mode)
