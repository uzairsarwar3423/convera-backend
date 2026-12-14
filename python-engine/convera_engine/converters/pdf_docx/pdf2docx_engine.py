"""Primary digital PDF-to-DOCX reconstruction engine powered by PyMuPDF + pdf2docx."""

from __future__ import annotations

import asyncio
import copy
import io
import os
import re
import zipfile
from pathlib import Path
from typing import Any

import docx
import structlog
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from PIL import Image

from convera_engine.converters.pdf_docx.inspector import (
    DocumentHeaderFooterSummary,
    PageProfile,
)
from convera_engine.converters.pdf_docx.styling import sanitize_xml_text

logger = structlog.get_logger(__name__)

_DIGITAL_KINDS = frozenset({"digital_flow", "digital_table_heavy", "digital_image_page"})
_WIDE_SPACE_RE = re.compile(r" {8,}")


def is_pdf2docx_available() -> bool:
    """Return True if both PyMuPDF (pymupdf) and pdf2docx are importable."""
    try:
        import pymupdf  # noqa: F401
        from pdf2docx import Converter  # noqa: F401

        return True
    except Exception:
        return False


def can_use_pdf2docx_for_document(
    pages: list[PageProfile],
    *,
    visual_fallback_pages: set[int] | None = None,
    compact_scale: float = 1.0,
    engine_preference: str = "auto",
) -> bool:
    """Return True when pdf2docx is the optimal engine for this document."""
    if engine_preference == "native":
        return False
    if compact_scale < 0.99:
        return False
    if visual_fallback_pages:
        return False
    if not pages:
        return False
    if any(p.page_kind not in _DIGITAL_KINDS for p in pages):
        return False
    # Extremely dense multi-page table documents (>4500 chars/page across >=15 pages)
    # can stall pdf2docx's O(N^2) layout analyzer; route them to the fast native builder.
    if len(pages) >= 15 and (sum(p.char_count for p in pages) / len(pages)) > 4500:
        return False
    return is_pdf2docx_available()


def _strip_black_shading_from_element(elem: Any) -> None:
    """Remove solid-black fill shading emitted on outlined boxes/paragraphs."""
    for shd in elem.xpath(".//w:shd"):
        fill = str(shd.get(qn("w:fill")) or "").strip().upper()
        if fill in {"000000", "010101", "020202"}:
            parent = shd.getparent()
            if parent is not None:
                parent.remove(shd)


def _unwrap_1x1_decorative_frame_tables(doc: docx.Document) -> None:
    """Unwrap single-cell outer border boxes that wrap body paragraphs/tables."""
    for tbl in list(doc.tables):
        if len(tbl.rows) != 1 or len(tbl.columns) != 1:
            continue
        cell = tbl.cell(0, 0)
        if len(cell.paragraphs) < 2 and not cell.tables:
            continue
        # Only unwrap if the single cell has no distinct background fill
        shd_list = cell._tc.xpath("./w:tcPr/w:shd")
        has_colored_fill = any(
            str(s.get(qn("w:fill")) or "").strip().upper()
            not in {"", "AUTO", "FFFFFF", "000000"}
            for s in shd_list
        )
        if has_colored_fill:
            continue

        tbl_elem = tbl._tbl
        parent = tbl_elem.getparent()
        if parent is None:
            continue
        insert_idx = list(parent).index(tbl_elem)
        for child in list(cell._tc):
            if child.tag in {qn("w:p"), qn("w:tbl")}:
                parent.insert(insert_idx, child)
                insert_idx += 1
        parent.remove(tbl_elem)


def _normalize_wide_spaces_to_right_tab(para: Any, printable_width_pt: float) -> None:
    """Convert `Label        Value` space-padding on a single-line paragraph into a right tab."""
    text = para.text or ""
    if "\n" in text or "\t" in text or not _WIDE_SPACE_RE.search(text):
        return
    parts = _WIDE_SPACE_RE.split(text.strip(), maxsplit=1)
    if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
        return
    # Avoid touching prose that happens to have multiple spaces if left side is huge
    if len(parts[0]) > 64 and len(parts[1]) > 40:
        return

    first_run = para.runs[0] if para.runs else None
    font_name = first_run.font.name if first_run else None
    font_size = first_run.font.size if first_run else None
    is_bold = first_run.bold if first_run else None
    color_rgb = first_run.font.color.rgb if (first_run and first_run.font.color) else None

    for r in list(para.runs):
        r._r.getparent().remove(r._r)

    r_left = para.add_run(parts[0].rstrip())
    r_tab = para.add_run("\t")
    r_right = para.add_run(parts[1].lstrip())
    for r in (r_left, r_tab, r_right):
        if font_name:
            r.font.name = font_name
        if font_size:
            r.font.size = font_size
        if is_bold is not None:
            r.bold = is_bold
        if color_rgb is not None:
            r.font.color.rgb = color_rgb

    tab_stops = para.paragraph_format.tab_stops
    tab_stops.clear_all()
    tab_stops.add_tab_stop(Pt(max(140.0, printable_width_pt)), WD_TAB_ALIGNMENT.RIGHT)


def _normalize_superscripts_and_sanitize_para(para: Any) -> None:
    """Sanitize XML text and normalize raised small runs into native Word superscripts."""
    sizes = [r.font.size.pt for r in para.runs if r.font.size is not None and r.text.strip()]
    base_sz = max(sizes) if sizes else 11.0
    for run in para.runs:
        cleaned = sanitize_xml_text(run.text or "")
        if cleaned != run.text:
            run.text = cleaned
        if run.font.superscript:
            continue
        rpr = run._r.find(qn("w:rPr"))
        if rpr is None:
            continue
        pos = rpr.find(qn("w:position"))
        pos_val = 0
        if pos is not None:
            try:
                pos_val = int(pos.get(qn("w:val")) or 0)
            except ValueError:
                pos_val = 0
        sz = run.font.size.pt if run.font.size is not None else base_sz
        txt = run.text.strip()
        is_raised_sup = pos_val >= 3 and sz <= base_sz * 0.82 and bool(txt)
        is_compact_sup = (
            base_sz >= 10.0
            and sz <= base_sz * 0.72
            and 1 <= len(txt) <= 4
            and txt.isalnum()
        )
        if is_raised_sup or is_compact_sup:
            run.font.superscript = True
            if pos is not None:
                rpr.remove(pos)


def _composite_transparent_media_onto_white(docx_path: Path) -> int:
    """Ensure PNG media inside word/media/ have white background instead of black alpha corners."""
    temp_path = docx_path.with_suffix(".tmp.docx")
    media_count = 0
    changed = False

    with zipfile.ZipFile(docx_path, "r") as zin, zipfile.ZipFile(
        temp_path, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.startswith("word/media/"):
                media_count += 1
                if item.filename.lower().endswith(".png"):
                    try:
                        with Image.open(io.BytesIO(data)) as im:
                            if im.mode in {"RGBA", "LA"} or (
                                im.mode == "P" and "transparency" in im.info
                            ):
                                rgba = im.convert("RGBA")
                                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                                bg.paste(rgba, mask=rgba.split()[3])
                                out_buf = io.BytesIO()
                                bg.convert("RGB").save(out_buf, format="PNG", optimize=True)
                                data = out_buf.getvalue()
                                changed = True
                    except Exception:
                        pass
            zout.writestr(item, data)

    if changed:
        temp_path.replace(docx_path)
    else:
        temp_path.unlink(missing_ok=True)
    return media_count


def _postprocess_pdf2docx_file(
    docx_path: Path,
    pages: list[PageProfile],
    hf_summary: DocumentHeaderFooterSummary,
) -> dict[str, Any]:
    """Apply Convera hygiene & layout normalization on a pdf2docx-generated DOCX."""
    doc = docx.Document(str(docx_path))

    _strip_black_shading_from_element(doc.element.body)
    _unwrap_1x1_decorative_frame_tables(doc)

    printable_w = 480.0
    if doc.sections:
        sec = doc.sections[0]
        try:
            pw = (
                (sec.page_width.pt or 595.0)
                - (sec.left_margin.pt or 54.0)
                - (sec.right_margin.pt or 54.0)
            )
            printable_w = max(180.0, pw)
        except Exception:
            printable_w = 480.0

    for para in doc.paragraphs:
        _normalize_superscripts_and_sanitize_para(para)
        _normalize_wide_spaces_to_right_tab(para, printable_w)

    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                for para in cell.paragraphs:
                    _normalize_superscripts_and_sanitize_para(para)

    # Ensure page count / section hygiene without inflating 0pt full-bleed cover margins.
    for sec_idx, sec in enumerate(doc.sections):
        if sec.top_margin is not None and sec.top_margin.pt < 0.0:
            sec.top_margin = Pt(0.0)
        if sec.bottom_margin is not None and sec.bottom_margin.pt < 0.0:
            sec.bottom_margin = Pt(0.0)

        is_cover_section = (
            sec_idx < len(pages) and pages[sec_idx].page_kind == "digital_image_page"
        )
        if is_cover_section and sec.page_height is not None:
            top_emu = int(sec.top_margin) if sec.top_margin is not None else 0
            bot_emu = int(sec.bottom_margin) if sec.bottom_margin is not None else 0
            avail_h = max(int(sec.page_height) - top_emu - bot_emu - 12700, 914400)
            for extent in doc.element.body.iter(qn("wp:extent")):
                try:
                    cx = int(extent.get("cx") or 0)
                    cy = int(extent.get("cy") or 0)
                except ValueError:
                    continue
                if cy > avail_h and cx > 0:
                    scale = avail_h / cy
                    extent.set("cx", str(max(1, int(cx * scale))))
                    extent.set("cy", str(avail_h))
                break

    doc.save(str(docx_path))
    media_count = _composite_transparent_media_onto_white(docx_path)

    page_modes = {str(p.page_index): "native_editable" for p in pages}
    page_kinds = {str(p.page_index): p.page_kind for p in pages}

    return {
        "pageCount": len(pages),
        "tablesCount": len(doc.tables),
        "imagesCount": media_count,
        "ocrPagesUsed": 0,
        "mixedOcrRegions": 0,
        "visualFallbackPages": [],
        "pageModes": page_modes,
        "pageKinds": page_kinds,
        "detectedHeaders": [hf_summary.header_text] if hf_summary.header_text else [],
        "detectedFooters": [hf_summary.footer_text] if hf_summary.footer_text else [],
        "engine": "pdf2docx",
    }


_CHUNK_PAGE_LIMIT = 10


def _merge_docx_chunks(chunk_paths: list[Path], out_path: Path) -> None:
    """Merge sequentially converted pdf2docx chunk documents without relationship collisions."""
    base_doc = docx.Document(str(chunk_paths[0]))
    base_body = base_doc.element.body
    base_sect = base_body.find(qn("w:sectPr"))

    rel_attrs = (qn("r:id"), qn("r:embed"), qn("r:link"))

    for chunk_idx, chunk_path in enumerate(chunk_paths[1:], start=1):
        sub_doc = docx.Document(str(chunk_path))
        rid_map: dict[str, str] = {}
        for old_rid, rel in sub_doc.part.rels.items():
            if rel.is_external:
                rid_map[old_rid] = base_doc.part.relate_to(
                    rel.target_ref, rel.reltype, is_external=True
                )
            elif "image" in rel.reltype or "media" in rel.target_part.partname:
                src_part = rel.target_part
                ext = Path(str(src_part.partname)).suffix or ".png"
                unique_name = PackURI(f"/word/media/c{chunk_idx}_{old_rid}{ext}")
                new_part = Part(
                    unique_name,
                    src_part.content_type,
                    src_part.blob,
                    base_doc.part.package,
                )
                rid_map[old_rid] = base_doc.part.relate_to(new_part, rel.reltype)

        # Insert page break before appending next chunk's pages
        pb_p = OxmlElement("w:p")
        pb_r = OxmlElement("w:r")
        pb_br = OxmlElement("w:br")
        pb_br.set(qn("w:type"), "page")
        pb_r.append(pb_br)
        pb_p.append(pb_r)
        if base_sect is not None:
            base_sect.addprevious(pb_p)
        else:
            base_body.append(pb_p)

        for child in sub_doc.element.body:
            if child.tag == qn("w:sectPr"):
                continue
            cloned = copy.deepcopy(child)
            if rid_map:
                for node in cloned.iter():
                    for attr in rel_attrs:
                        val = node.get(attr)
                        if val and val in rid_map:
                            node.set(attr, rid_map[val])
            if base_sect is not None:
                base_sect.addprevious(cloned)
            else:
                base_body.append(cloned)

    base_doc.save(str(out_path))


def _convert_sync_pdf2docx(
    pdf_path: Path,
    docx_path: Path,
    pages: list[PageProfile],
    hf_summary: DocumentHeaderFooterSummary,
) -> dict[str, Any]:
    """Run pdf2docx synchronously in a worker thread, chunking large docs to prevent stalls."""
    from pdf2docx import Converter

    cpu_count = os.cpu_count() or 2
    total_pages = len(pages)

    if total_pages <= 12:
        cv = Converter(str(pdf_path))
        try:
            cv.convert(
                str(docx_path),
                start=0,
                end=None,
                multi_processing=False,
                cpu_count=min(2, cpu_count),
            )
        finally:
            cv.close()
    else:
        chunk_paths: list[Path] = []
        try:
            for start in range(0, total_pages, _CHUNK_PAGE_LIMIT):
                end = min(total_pages, start + _CHUNK_PAGE_LIMIT)
                chunk_out = docx_path.with_name(f"{docx_path.stem}.chunk_{start}_{end}.docx")
                cv = Converter(str(pdf_path))
                try:
                    cv.convert(
                        str(chunk_out),
                        pages=list(range(start, end)),
                        multi_processing=False,
                        cpu_count=min(2, cpu_count),
                    )
                finally:
                    cv.close()
                chunk_paths.append(chunk_out)
            _merge_docx_chunks(chunk_paths, docx_path)
        finally:
            for cp in chunk_paths:
                cp.unlink(missing_ok=True)

    return _postprocess_pdf2docx_file(docx_path, pages, hf_summary)


async def convert_with_pdf2docx(
    pdf_path: Path,
    docx_path: Path,
    pages: list[PageProfile],
    hf_summary: DocumentHeaderFooterSummary,
) -> dict[str, Any]:
    """Async wrapper converting digital PDFs via pdf2docx + post-processing."""
    logger.info(
        "pdf_docx_using_pdf2docx",
        pages=len(pages),
        kinds=[p.page_kind for p in pages[:5]],
    )
    return await asyncio.to_thread(_convert_sync_pdf2docx, pdf_path, docx_path, pages, hf_summary)
