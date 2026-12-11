"""Tool 6: PowerPoint to Word (`ppt-to-word`) using python-pptx + python-docx."""

from __future__ import annotations

import io
import shutil

import docx
import pypdfium2 as pdfium
from docx.shared import Inches
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE

from convera_engine.converters.common import derive_output_filename
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult
from convera_engine.libreoffice.runner import LibreOfficeRunner


async def convert_ppt_to_word(ctx: ConverterContext) -> ConverterResult:
    """Extract slide titles, text, tables, images, and speaker notes into a .docx file."""
    src_spec = ctx.inputs[0]
    if src_spec.local_path is None:
        raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local PowerPoint presentation.")

    include_notes = bool(ctx.options.get("includeNotes", True))
    include_thumbnails = bool(ctx.options.get("includeThumbnails", False))

    await ctx.emit_stage("converting", "Extracting slides into Word document...")

    thumbnail_paths = []
    if include_thumbnails:
        runner = LibreOfficeRunner(timeout_seconds=120)
        pdf_path = await runner.convert(
            src_spec.local_path,
            ctx.sandbox.scratch_dir / "lo_thumbs",
            "pdf",
            profile_base_dir=ctx.sandbox.scratch_dir,
        )
        pdf_doc = pdfium.PdfDocument(str(pdf_path))
        try:
            for idx in range(len(pdf_doc)):
                page = pdf_doc[idx]
                try:
                    bmp = page.render(scale=120 / 72.0)
                    try:
                        thumb_file = ctx.sandbox.scratch_dir / f"thumb_{idx + 1:03d}.png"
                        bmp.to_pil().save(thumb_file, format="PNG")
                        thumbnail_paths.append(thumb_file)
                    finally:
                        bmp.close()
                finally:
                    page.close()
        finally:
            pdf_doc.close()

    prs = Presentation(str(src_spec.local_path))
    doc = docx.Document()

    for slide_idx, slide in enumerate(prs.slides):
        await ctx.check_cancelled()
        title_text = ""
        if slide.shapes.title and slide.shapes.title.has_text_frame:
            title_text = slide.shapes.title.text_frame.text.strip()

        heading = f"Slide {slide_idx + 1}: {title_text}" if title_text else f"Slide {slide_idx + 1}"
        doc.add_heading(heading, level=2)

        if include_thumbnails and slide_idx < len(thumbnail_paths):
            doc.add_picture(str(thumbnail_paths[slide_idx]), width=Inches(5.5))

        ordered_shapes = sorted(slide.shapes, key=lambda s: (int(s.top or 0), int(s.left or 0)))
        for shape in ordered_shapes:
            if slide.shapes.title is not None and shape == slide.shapes.title:
                continue

            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    text = para.text.strip()
                    if text:
                        style = "List Bullet" if para.level > 0 else None
                        doc.add_paragraph(text, style=style)
            elif shape.has_table:
                tbl_data = shape.table
                word_tbl = doc.add_table(rows=len(tbl_data.rows), cols=len(tbl_data.columns))
                word_tbl.style = "Table Grid"
                for r_idx, row in enumerate(tbl_data.rows):
                    for c_idx, cell in enumerate(row.cells):
                        word_tbl.cell(r_idx, c_idx).text = cell.text.strip()
            elif shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    img_stream = io.BytesIO(shape.image.blob)
                    doc.add_picture(img_stream, width=Inches(5.0))
                except Exception:
                    pass

        if include_notes and slide.has_notes_slide:
            notes_tf = slide.notes_slide.notes_text_frame
            notes_text = notes_tf.text.strip() if notes_tf else ""
            if notes_text:
                p_lbl = doc.add_paragraph()
                run_lbl = p_lbl.add_run("Speaker Notes:")
                run_lbl.bold = True
                doc.add_paragraph(notes_text)

    out_name = derive_output_filename(
        ctx.options.get("outputFilename"), src_spec.filename, "_notes", ".docx"
    )
    out_path = ctx.sandbox.safe_output_path(out_name)
    tmp_out = ctx.sandbox.scratch_dir / out_name
    doc.save(str(tmp_out))
    shutil.move(str(tmp_out), str(out_path))

    return ConverterResult(
        output_path=out_path,
        output_filename=out_name,
        output_extension=".docx",
        output_mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        metadata={"slideCount": len(prs.slides)},
    )
