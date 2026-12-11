"""Tool 8: PDF to Image (`pdf-to-image`) using pypdfium2 + Pillow (Apache-2.0/BSD)."""

from __future__ import annotations

import zipfile

import pypdfium2 as pdfium

from convera_engine.converters.common import derive_output_filename, parse_page_range
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult

MAX_RENDER_LONGEST_EDGE_PX = 4096


async def convert_pdf_to_image(ctx: ConverterContext) -> ConverterResult:
    """Render PDF pages into PNG/JPG images (single file or ZIP archive for >1 page)."""
    src_spec = ctx.inputs[0]
    if src_spec.local_path is None:
        raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local PDF file.")

    img_format = str(ctx.options.get("format", "png")).lower()
    if img_format not in {"png", "jpg"}:
        raise PermanentJobError("VALIDATION_ERROR", f"Unsupported image format: {img_format!r}")

    dpi = int(ctx.options.get("dpi", 150))
    if dpi not in {150, 300}:
        raise PermanentJobError("VALIDATION_ERROR", f"Unsupported DPI value: {dpi}")

    page_range_raw = ctx.options.get("pageRange")
    custom_name = ctx.options.get("outputFilename")

    await ctx.emit_stage("converting", f"Rendering PDF pages at {dpi} DPI...")

    pdf_doc = pdfium.PdfDocument(str(src_spec.local_path))
    try:
        total_pages = len(pdf_doc)
        if isinstance(page_range_raw, str) and page_range_raw.strip():
            indices = parse_page_range(page_range_raw, total_pages)
        else:
            indices = list(range(total_pages))

        rendered_paths = []
        base_scale = dpi / 72.0
        ext = ".png" if img_format == "png" else ".jpg"

        for idx in indices:
            await ctx.check_cancelled()
            page = pdf_doc[idx]
            try:
                w_pt, h_pt = page.get_size()
                longest_pt = max(w_pt, h_pt, 1.0)
                scale = min(base_scale, MAX_RENDER_LONGEST_EDGE_PX / longest_pt)
                bitmap = page.render(scale=scale)
                try:
                    pil_img = bitmap.to_pil()
                    if (
                        img_format == "jpg" and pil_img.mode != "RGB"
                    ) or pil_img.mode not in {"RGB", "RGBA", "L"}:
                        pil_img = pil_img.convert("RGB")

                    img_path = ctx.sandbox.scratch_dir / f"page_{idx + 1:03d}{ext}"
                    if img_format == "png":
                        pil_img.save(img_path, format="PNG", optimize=True)
                    else:
                        pil_img.save(img_path, format="JPEG", quality=90, subsampling=0)
                    rendered_paths.append(img_path)
                finally:
                    bitmap.close()
            finally:
                page.close()
    finally:
        pdf_doc.close()

    if len(rendered_paths) == 1:
        single_path = rendered_paths[0]
        out_name = derive_output_filename(custom_name, src_spec.filename, "_page", ext)
        out_path = ctx.sandbox.safe_output_path(out_name)
        out_path.write_bytes(single_path.read_bytes())
        mime = "image/png" if img_format == "png" else "image/jpeg"
        return ConverterResult(
            output_path=out_path,
            output_filename=out_name,
            output_extension=ext,
            output_mime_type=mime,
            metadata={"renderedPages": 1, "dpi": dpi, "format": img_format},
        )

    out_name = derive_output_filename(custom_name, src_spec.filename, "_images", ".zip")
    out_path = ctx.sandbox.safe_output_path(out_name)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for img_path in rendered_paths:
            archive.write(img_path, arcname=img_path.name)

    return ConverterResult(
        output_path=out_path,
        output_filename=out_name,
        output_extension=".zip",
        output_mime_type="application/zip",
        metadata={"renderedPages": len(rendered_paths), "dpi": dpi, "format": img_format},
    )
