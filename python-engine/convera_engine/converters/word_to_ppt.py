"""Tool 5: Word to PowerPoint (`word-to-ppt`) using python-docx + python-pptx."""

from __future__ import annotations

from dataclasses import dataclass, field

import docx
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt

from convera_engine.converters.common import derive_output_filename
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult


@dataclass
class _SlideDraft:
    title: str
    bullets: list[str] = field(default_factory=list)
    tables: list[list[list[str]]] = field(default_factory=list)


def _apply_slide_theme(slide, *, dark: bool) -> tuple[RGBColor, RGBColor]:
    bg_color = RGBColor(0x09, 0x09, 0x0B) if dark else RGBColor(0xFF, 0xFF, 0xFF)
    fg_color = RGBColor(0xFF, 0xFF, 0xFF) if dark else RGBColor(0x09, 0x09, 0x0B)
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = bg_color
    return bg_color, fg_color


def _add_content_slide(
    prs: Presentation,
    title: str,
    bullets: list[str],
    *,
    dark: bool,
) -> None:
    blank_layout = prs.slide_layouts[6]
    slide = prs.slides.add_slide(blank_layout)
    _, fg = _apply_slide_theme(slide, dark=dark)

    title_box = slide.shapes.add_textbox(Inches(0.7), Inches(0.5), Inches(11.9), Inches(0.9))
    title_tf = title_box.text_frame
    title_tf.word_wrap = True
    p_title = title_tf.paragraphs[0]
    p_title.text = title[:120]
    p_title.font.size = Pt(26)
    p_title.font.bold = True
    p_title.font.color.rgb = fg

    body_box = slide.shapes.add_textbox(Inches(0.7), Inches(1.5), Inches(11.9), Inches(5.3))
    body_tf = body_box.text_frame
    body_tf.word_wrap = True
    for idx, bullet in enumerate(bullets):
        p = body_tf.paragraphs[0] if idx == 0 else body_tf.add_paragraph()
        p.text = f"• {bullet}"
        p.font.size = Pt(16)
        p.font.color.rgb = fg
        p.space_after = Pt(10)


def _add_table_slide(
    prs: Presentation,
    title: str,
    rows: list[list[str]],
    *,
    dark: bool,
) -> None:
    if not rows or not rows[0]:
        return
    blank_layout = prs.slide_layouts[6]
    slide = prs.slides.add_slide(blank_layout)
    _, fg = _apply_slide_theme(slide, dark=dark)

    title_box = slide.shapes.add_textbox(Inches(0.7), Inches(0.4), Inches(11.9), Inches(0.7))
    p = title_box.text_frame.paragraphs[0]
    p.text = title[:120]
    p.font.size = Pt(22)
    p.font.bold = True
    p.font.color.rgb = fg

    n_rows = min(len(rows), 14)
    n_cols = min(len(rows[0]), 8)
    table_shape = slide.shapes.add_table(
        n_rows, n_cols, Inches(0.7), Inches(1.3), Inches(11.9), Inches(5.2)
    )
    table = table_shape.table
    for r in range(n_rows):
        for c in range(n_cols):
            cell = table.cell(r, c)
            val = rows[r][c] if c < len(rows[r]) else ""
            cell.text = val[:120]
            for para in cell.text_frame.paragraphs:
                para.font.size = Pt(12)
                if r == 0:
                    para.font.bold = True


async def convert_word_to_ppt(ctx: ConverterContext) -> ConverterResult:
    """Transform a structured .docx document into a clean 16:9 PowerPoint deck."""
    src_spec = ctx.inputs[0]
    if src_spec.local_path is None:
        raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local Word document.")

    split_by = str(ctx.options.get("splitBy", "headings")).lower()
    dark_theme = str(ctx.options.get("theme", "light")).lower() == "dark"

    await ctx.emit_stage("converting", "Building slides from Word document...")

    doc = docx.Document(str(src_spec.local_path))
    drafts: list[_SlideDraft] = []
    current = _SlideDraft(title=src_spec.filename.rsplit(".", 1)[0])

    # Iterate document body children in order (paragraphs + tables)
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    for child in doc.element.body:
        await ctx.check_cancelled()
        if isinstance(child, CT_P):
            para = Paragraph(child, doc)
            text = para.text.strip()
            if not text:
                continue
            style_name = (para.style.name if para.style else "") or ""
            is_heading = style_name.startswith("Heading 1") or (
                split_by == "headings" and style_name.startswith("Heading 2")
            )
            if is_heading:
                if current.bullets or current.tables:
                    drafts.append(current)
                current = _SlideDraft(title=text)
            else:
                current.bullets.append(text)
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            matrix = [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
            if matrix:
                current.tables.append(matrix)

    if current.bullets or current.tables or not drafts:
        drafts.append(current)

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    for draft in drafts:
        if draft.bullets:
            chunk: list[str] = []
            char_count = 0
            for bullet in draft.bullets:
                if chunk and (len(chunk) >= 6 or char_count + len(bullet) > 650):
                    _add_content_slide(prs, draft.title, chunk, dark=dark_theme)
                    chunk = []
                    char_count = 0
                chunk.append(bullet)
                char_count += len(bullet)
            if chunk:
                _add_content_slide(prs, draft.title, chunk, dark=dark_theme)
        elif not draft.tables:
            _add_content_slide(prs, draft.title, [""], dark=dark_theme)

        for tbl_rows in draft.tables:
            _add_table_slide(prs, draft.title, tbl_rows, dark=dark_theme)

    out_name = derive_output_filename(
        ctx.options.get("outputFilename"), src_spec.filename, "_slides", ".pptx"
    )
    out_path = ctx.sandbox.safe_output_path(out_name)
    prs.save(str(out_path))

    return ConverterResult(
        output_path=out_path,
        output_filename=out_name,
        output_extension=".pptx",
        output_mime_type=(
            "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        ),
        metadata={"slideCount": len(prs.slides), "theme": "dark" if dark_theme else "light"},
    )
