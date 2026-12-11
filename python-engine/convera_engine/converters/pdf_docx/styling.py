"""Font, color, list, hyperlink, and OOXML XML helpers for PDF-to-DOCX fidelity."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Pt, RGBColor

from convera_engine.converters.pdf_docx.ir import ScriptMode

SUBSET_PREFIX_RE = re.compile(r"^[A-Z]{6}\+")
XML_INVALID_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]")
BULLET_PREFIX_RE = re.compile(r"^([•●◦▪▫‣\-\*])\s+(.+)$")
NUMBERED_PREFIX_RE = re.compile(
    r"^(?:(\d{1,3}|[a-zA-Z]|[ivxlcdmIVXLCDM]{1,5})[.)]|\((\d{1,3}|[a-zA-Z])\))\s+(.+)$"
)
URL_IN_TEXT_RE = re.compile(r"^(https?://\S+|mailto:\S+)$", re.IGNORECASE)


def sanitize_xml_text(text: str) -> str:
    """Strip NULL bytes and XML-disallowed control characters emitted by some PDF fonts."""
    if not text:
        return ""
    return XML_INVALID_CHARS_RE.sub("", text)

FONT_ALIAS_MAP: dict[str, str] = {
    "timesnewromanpsmt": "Times New Roman",
    "timesnewromanps": "Times New Roman",
    "timesnewroman": "Times New Roman",
    "times-roman": "Times New Roman",
    "times": "Times New Roman",
    "arialmt": "Arial",
    "arial": "Arial",
    "helvetica": "Arial",
    "calibri": "Calibri",
    "cambria": "Cambria",
    "carlito": "Calibri",
    "caladea": "Cambria",
    "liberationsans": "Liberation Sans",
    "liberationserif": "Liberation Serif",
    "liberationmono": "Courier New",
    "couriernewpsmt": "Courier New",
    "couriernew": "Courier New",
    "courier": "Courier New",
    "georgia": "Georgia",
    "verdana": "Verdana",
    "tahoma": "Tahoma",
    "segoeui": "Segoe UI",
    "notosans": "Noto Sans",
    "notoserif": "Noto Serif",
    "dejavusans": "DejaVu Sans",
}


@dataclass(frozen=True, slots=True)
class NormalizedFontStyle:
    """Normalized Word font family and style attributes extracted from a PDF font name."""

    family: str
    bold: bool
    italic: bool


@dataclass(frozen=True, slots=True)
class StyledTextRun:
    """Formatted inline text run with font, size, script alignment, color, and hyperlink."""

    text: str
    font_family: str
    font_size_pt: float
    bold: bool = False
    italic: bool = False
    underline: bool = False
    script_mode: ScriptMode = "normal"
    is_monospace: bool = False
    color_rgb: tuple[int, int, int] | None = None
    highlight_rgb: tuple[int, int, int] | None = None
    hyperlink_uri: str | None = None


@lru_cache(maxsize=512)
def normalize_pdf_font(fontname: str | None) -> NormalizedFontStyle:
    """Normalize subsetted PDF font names (`ABCDEF+Calibri-BoldItalic`) into Word styles."""
    raw = str(fontname or "").strip()
    if not raw:
        return NormalizedFontStyle(family="Calibri", bold=False, italic=False)

    cleaned = SUBSET_PREFIX_RE.sub("", raw)
    lower = cleaned.lower()

    is_bold = any(
        token in lower
        for token in ("bold", "semibold", "demibold", "heavy", "black", "medi", "bd")
    )
    is_italic = any(token in lower for token in ("italic", "oblique", "slant", "ital"))

    base = re.split(r"[-,_]", cleaned)[0]
    base = re.sub(
        r"(BoldItalic|BoldOblique|Bold|Semibold|Demibold|Medium|Regular|Italic|Oblique|Light|Thin|Black|PSMT|PS|MT)$",
        "",
        base,
        flags=re.IGNORECASE,
    )
    compact = re.sub(r"[^a-z0-9]", "", base.lower())
    family = FONT_ALIAS_MAP.get(compact)
    if not family:
        family = re.sub(r"([a-z])([A-Z])", r"\1 \2", base).strip() or "Calibri"

    return NormalizedFontStyle(family=family, bold=is_bold, italic=is_italic)


def is_monospace_font(font_family: str) -> bool:
    """Return True if normalized font family represents monospace/code typography."""
    low = font_family.lower()
    return any(tok in low for tok in ("courier", "consolas", "mono", "menlo", "code"))


def pdf_color_to_rgb(color: Any) -> tuple[int, int, int] | None:
    """Convert pdfminer/pdfplumber color tuple (Gray, RGB, or CMYK) into 0..255 RGB."""
    if color is None:
        return None
    if isinstance(color, (int, float)):
        v = max(0, min(255, int(round(float(color) * 255))))
        return (v, v, v)
    if not isinstance(color, (list, tuple)) or not color:
        return None
    try:
        vals = [float(x) for x in color]
    except (TypeError, ValueError):
        return None

    if len(vals) == 1:
        v = max(0, min(255, int(round(vals[0] * 255))))
        return (v, v, v)
    if len(vals) == 3:
        return tuple(max(0, min(255, int(round(v * 255)))) for v in vals)  # type: ignore[return-value]
    if len(vals) == 4:
        c, m, y, k = vals
        r = max(0, min(255, int(round(255 * (1.0 - c) * (1.0 - k)))))
        g = max(0, min(255, int(round(255 * (1.0 - m) * (1.0 - k)))))
        b = max(0, min(255, int(round(255 * (1.0 - y) * (1.0 - k)))))
        return (r, g, b)
    return None


def rgb_luminance(rgb: tuple[int, int, int] | None) -> float:
    """Compute perceptual relative luminance in [0, 1] for an RGB triplet."""
    if rgb is None:
        return 0.0
    return (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255.0


def is_near_black(rgb: tuple[int, int, int] | None) -> bool:
    if rgb is None:
        return True
    return rgb[0] <= 24 and rgb[1] <= 24 and rgb[2] <= 24


def is_dark_color(rgb: tuple[int, int, int] | None) -> bool:
    if rgb is None:
        return False
    return rgb_luminance(rgb) < 0.42


def is_near_white(rgb: tuple[int, int, int] | None) -> bool:
    if rgb is None:
        return True
    return rgb[0] >= 242 and rgb[1] >= 242 and rgb[2] >= 242


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return f"{rgb[0]:02X}{rgb[1]:02X}{rgb[2]:02X}"


def detect_list_prefix(text: str) -> tuple[str | None, str]:
    """Detect bullet or numbered list marker -> ('bullet'|'number'|None, clean_text)."""
    stripped = text.strip()
    bullet_match = BULLET_PREFIX_RE.match(stripped)
    if bullet_match:
        return ("bullet", bullet_match.group(2).strip())

    num_match = NUMBERED_PREFIX_RE.match(stripped)
    if num_match:
        body = num_match.group(3).strip()
        if body:
            return ("number", body)

    return (None, text)


def infer_paragraph_alignment(
    x0: float,
    x1: float,
    area_left: float,
    area_right: float,
) -> WD_ALIGN_PARAGRAPH:
    """Infer left, center, or right alignment from horizontal placement within content box."""
    avail_w = max(area_right - area_left, 1.0)
    line_w = max(x1 - x0, 0.0)
    if line_w <= 0:
        return WD_ALIGN_PARAGRAPH.LEFT

    left_gap = max(x0 - area_left, 0.0)
    right_gap = max(area_right - x1, 0.0)

    # Full-width multi-line or justified text starts near left edge
    if left_gap <= 14.0:
        if right_gap <= 18.0 and line_w > avail_w * 0.78:
            return WD_ALIGN_PARAGRAPH.LEFT
        return WD_ALIGN_PARAGRAPH.LEFT

    if right_gap <= 14.0 and left_gap > avail_w * 0.25:
        return WD_ALIGN_PARAGRAPH.RIGHT

    if abs(left_gap - right_gap) <= max(16.0, avail_w * 0.08) and left_gap > 20.0:
        return WD_ALIGN_PARAGRAPH.CENTER

    return WD_ALIGN_PARAGRAPH.LEFT


def apply_run_formatting(
    run: docx.text.run.Run,
    spec: StyledTextRun,
    *,
    has_dark_bg: bool = False,
) -> None:
    """Apply font family, size, weight, italic, underline, color, and shading to a DOCX run."""
    run.font.name = spec.font_family
    run.font.size = Pt(max(5.5, min(72.0, spec.font_size_pt)))
    run.bold = spec.bold
    run.italic = spec.italic
    run.underline = spec.underline
    if spec.script_mode == "superscript":
        run.font.superscript = True
    elif spec.script_mode == "subscript":
        run.font.subscript = True

    hl = spec.highlight_rgb
    effective_dark_bg = has_dark_bg or (hl is not None and is_dark_color(hl))

    # Avoid dark shading on dark text when highlight resembles background
    if hl is not None and not is_near_white(hl):
        if not is_dark_color(hl) or rgb_luminance(spec.color_rgb) >= 0.55:
            shd = parse_xml(
                f'<w:shd {nsdecls("w")} w:val="clear" w:color="auto" w:fill="{rgb_to_hex(hl)}"/>'
            )
            run._r.get_or_add_rPr().append(shd)
        else:
            effective_dark_bg = has_dark_bg

    if spec.color_rgb is not None:
        if rgb_luminance(spec.color_rgb) >= 0.85 and not effective_dark_bg:
            # Guard white text from vanishing on a white canvas when background is omitted
            run.font.color.rgb = RGBColor(24, 24, 27)
        elif not is_near_black(spec.color_rgb) or effective_dark_bg:
            run.font.color.rgb = RGBColor(*spec.color_rgb)


def append_styled_runs(
    paragraph: docx.text.paragraph.Paragraph,
    runs: list[StyledTextRun],
    *,
    has_dark_bg: bool = False,
) -> None:
    """Append styled runs, tabs, and real clickable OOXML `<w:hyperlink>` nodes to a paragraph."""
    for spec in runs:
        clean_text = sanitize_xml_text(spec.text)
        if not clean_text:
            continue
        if clean_text == "\t":
            paragraph.add_run().add_tab()
        elif spec.hyperlink_uri:
            append_hyperlink(paragraph, spec)
        else:
            run = paragraph.add_run(clean_text)
            apply_run_formatting(run, spec, has_dark_bg=has_dark_bg)


def append_hyperlink(paragraph: docx.text.paragraph.Paragraph, spec: StyledTextRun) -> None:
    """Insert an editable clickable `<w:hyperlink>` into a Word paragraph."""
    clean_text = sanitize_xml_text(spec.text)
    if not clean_text:
        return
    uri = sanitize_xml_text(spec.hyperlink_uri or "")
    if not uri.lower().startswith(("http://", "https://", "mailto:")):
        run = paragraph.add_run(clean_text)
        apply_run_formatting(run, spec)
        return

    part = paragraph.part
    r_id = part.relate_to(uri, docx.opc.constants.RELATIONSHIP_TYPE.HYPERLINK, is_external=True)

    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), r_id)

    w_run = OxmlElement("w:r")
    r_pr = OxmlElement("w:rPr")

    r_fonts = OxmlElement("w:rFonts")
    r_fonts.set(qn("w:ascii"), spec.font_family)
    r_fonts.set(qn("w:hAnsi"), spec.font_family)
    r_pr.append(r_fonts)

    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(int(round(max(6.0, min(72.0, spec.font_size_pt)) * 2))))
    r_pr.append(sz)

    color = OxmlElement("w:color")
    color_hex = (
        rgb_to_hex(spec.color_rgb)
        if spec.color_rgb and not is_near_black(spec.color_rgb)
        else "1D4ED8"
    )
    color.set(qn("w:val"), color_hex)
    r_pr.append(color)

    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    r_pr.append(underline)

    if spec.bold:
        r_pr.append(OxmlElement("w:b"))
    if spec.italic:
        r_pr.append(OxmlElement("w:i"))
    if spec.script_mode in ("superscript", "subscript"):
        va = OxmlElement("w:vertAlign")
        va.set(qn("w:val"), spec.script_mode)
        r_pr.append(va)

    w_run.append(r_pr)
    w_t = OxmlElement("w:t")
    w_t.set(qn("xml:space"), "preserve")
    w_t.text = clean_text
    w_run.append(w_t)
    hyperlink.append(w_run)
    paragraph._p.append(hyperlink)


def add_page_number_field(
    paragraph: docx.text.paragraph.Paragraph, font_size_pt: float = 9.0
) -> None:
    """Append an authentic Word `PAGE` XML field (`w:fldSimple`) for headers/footers."""
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), "PAGE")
    w_run = OxmlElement("w:r")
    r_pr = OxmlElement("w:rPr")
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(int(round(font_size_pt * 2))))
    r_pr.append(sz)
    w_run.append(r_pr)
    w_t = OxmlElement("w:t")
    w_t.text = "1"
    w_run.append(w_t)
    fld.append(w_run)
    paragraph._p.append(fld)


def set_cell_shading(cell: docx.table._Cell, fill_hex: str) -> None:
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shd)


def set_cell_width(cell: docx.table._Cell, width_pt: float) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for existing in tc_pr.findall(qn("w:tcW")):
        tc_pr.remove(existing)
    tc_w = OxmlElement("w:tcW")
    tc_w.set(qn("w:w"), str(max(120, int(round(width_pt * 20)))))
    tc_w.set(qn("w:type"), "dxa")
    tc_pr.append(tc_w)


def set_row_min_height(row: docx.table._Row, height_pt: float) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_h = OxmlElement("w:trHeight")
    tr_h.set(qn("w:val"), str(max(180, int(round(height_pt * 20)))))
    tr_h.set(qn("w:hRule"), "atLeast")
    tr_pr.append(tr_h)


def set_cell_borders(
    cell: docx.table._Cell,
    *,
    top: bool = True,
    bottom: bool = True,
    left: bool = True,
    right: bool = True,
    color_hex: str = "D4D4D8",
    sz_eighths_pt: int = 4,
) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for existing in tc_pr.findall(qn("w:tcBorders")):
        tc_pr.remove(existing)
    borders = OxmlElement("w:tcBorders")
    for side, enabled in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        el = OxmlElement(f"w:{side}")
        if enabled:
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), str(sz_eighths_pt))
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), color_hex)
        else:
            el.set(qn("w:val"), "nil")
        borders.append(el)
    tc_pr.append(borders)


def set_section_columns(
    section: docx.section.Section, num_cols: int, space_pt: float = 24.0
) -> None:
    sect_pr = section._sectPr
    for existing in sect_pr.findall(qn("w:cols")):
        sect_pr.remove(existing)
    cols = OxmlElement("w:cols")
    cols.set(qn("w:num"), str(max(1, num_cols)))
    cols.set(qn("w:space"), str(int(round(space_pt * 20))))
    sect_pr.append(cols)


def configure_layout_grid_cell(cell: docx.table._Cell, width_pt: float) -> None:
    """Configure an invisible, borderless container cell for side-by-side PDF blocks."""
    set_cell_width(cell, width_pt)
    set_cell_borders(cell, top=False, bottom=False, left=False, right=False)
    set_cell_margins(cell, top_dxa=0, bottom_dxa=0, left_dxa=60, right_dxa=60)


def set_cell_margins(
    cell: docx.table._Cell,
    *,
    top_dxa: int = 18,
    bottom_dxa: int = 18,
    left_dxa: int = 50,
    right_dxa: int = 50,
) -> None:
    """Set compact OOXML cell padding in dxa to match PDF table row heights cleanly."""
    tc_pr = cell._tc.get_or_add_tcPr()
    for existing in tc_pr.findall(qn("w:tcMar")):
        tc_pr.remove(existing)
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (
        ("top", top_dxa),
        ("bottom", bottom_dxa),
        ("left", left_dxa),
        ("right", right_dxa),
    ):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(max(0, val)))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)
