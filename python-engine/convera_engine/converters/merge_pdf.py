"""Tool 12: Merge PDF (`merge-pdf`) using pikepdf."""

from __future__ import annotations

import pikepdf

from convera_engine.converters.common import derive_output_filename
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult


async def convert_merge_pdf(ctx: ConverterContext) -> ConverterResult:
    """Combine 2 to 20 ordered PDF documents into a single linearized PDF."""
    if len(ctx.inputs) < 2:
        raise PermanentJobError("VALIDATION_ERROR", "Merge PDF requires at least 2 input PDFs.")

    await ctx.emit_stage("converting", f"Merging {len(ctx.inputs)} PDF files...")
    first_spec = ctx.inputs[0]
    out_name = derive_output_filename(
        ctx.options.get("outputFilename"), first_spec.filename, "_merged", ".pdf"
    )
    out_path = ctx.sandbox.safe_output_path(out_name)

    total_pages = 0
    with pikepdf.Pdf.new() as merged:
        opened: list[pikepdf.Pdf] = []
        try:
            for item in ctx.inputs:
                await ctx.check_cancelled()
                if item.local_path is None:
                    raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local input file.")
                pdf = pikepdf.open(item.local_path)
                opened.append(pdf)
                merged.pages.extend(pdf.pages)
                total_pages += len(pdf.pages)

            merged.save(out_path, linearize=True)
        finally:
            for pdf in opened:
                pdf.close()

    return ConverterResult(
        output_path=out_path,
        output_filename=out_name,
        output_extension=".pdf",
        output_mime_type="application/pdf",
        metadata={"mergedFiles": len(ctx.inputs), "totalPages": total_pages},
    )
