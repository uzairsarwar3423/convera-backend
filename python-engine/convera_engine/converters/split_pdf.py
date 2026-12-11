"""Tool 11: Split PDF (`split-pdf`) using pikepdf."""

from __future__ import annotations

import asyncio
import zipfile
from pathlib import Path

import pikepdf

from convera_engine.converters.common import derive_output_filename, parse_page_range
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult


def _open_source_pdf(src_path: Path) -> pikepdf.Pdf:
    """Open source PDF with clear domain errors for encrypted or malformed files."""
    try:
        pdf = pikepdf.open(src_path)
    except pikepdf.PasswordError as exc:
        raise PermanentJobError(
            "PASSWORD_PROTECTED_PDF",
            "This PDF is password-protected and cannot be split.",
        ) from exc
    except pikepdf.PdfError as exc:
        raise PermanentJobError(
            "CORRUPTED_FILE",
            "The uploaded PDF appears corrupted or unreadable.",
        ) from exc

    if len(pdf.pages) == 0:
        pdf.close()
        raise PermanentJobError("CORRUPTED_FILE", "The PDF document contains no pages.")
    return pdf


def _split_range_sync(
    src_path: Path,
    out_path: Path,
    page_range: str,
) -> tuple[int, int]:
    """Extract selected 1-based page ranges into a clean, compact single PDF."""
    with _open_source_pdf(src_path) as src_pdf:
        total_pages = len(src_pdf.pages)
        selected_indices = parse_page_range(page_range, total_pages)

        with pikepdf.Pdf.new() as out_pdf:
            for idx in selected_indices:
                out_pdf.pages.append(src_pdf.pages[idx])
            out_pdf.remove_unreferenced_resources()
            out_pdf.save(
                out_path,
                compress_streams=True,
                object_stream_mode=pikepdf.ObjectStreamMode.generate,
            )

        return len(selected_indices), total_pages


def _split_all_sync(
    src_path: Path,
    scratch_dir: Path,
    out_path: Path,
) -> int:
    """Burst each page into its own compact PDF archived as a ZIP."""
    with _open_source_pdf(src_path) as src_pdf:
        total_pages = len(src_pdf.pages)
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for idx in range(total_pages):
                page_file = scratch_dir / f"page_{idx + 1:03d}.pdf"
                with pikepdf.Pdf.new() as single_pdf:
                    single_pdf.pages.append(src_pdf.pages[idx])
                    single_pdf.remove_unreferenced_resources()
                    single_pdf.save(
                        page_file,
                        compress_streams=True,
                        object_stream_mode=pikepdf.ObjectStreamMode.generate,
                    )
                archive.write(page_file, arcname=Path(page_file).name)
        return total_pages


async def convert_split_pdf(ctx: ConverterContext) -> ConverterResult:
    """Split a PDF by extracting the requested page range (default) or all pages."""
    src_spec = ctx.inputs[0]
    src_path = src_spec.local_path
    if src_path is None:
        raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local input file.")

    mode = str(ctx.options.get("mode") or "range")
    custom_name = ctx.options.get("outputFilename")

    await ctx.emit_progress("converting", "Splitting PDF pages...", 30)

    if mode == "range":
        page_range = str(ctx.options.get("pageRange", ""))
        out_name = derive_output_filename(
            custom_name, src_spec.filename, "_split", ".pdf"
        )
        out_path = ctx.sandbox.safe_output_path(out_name)

        selected_count, total_pages = await asyncio.to_thread(
            _split_range_sync, src_path, out_path, page_range
        )
        await ctx.check_cancelled()
        await ctx.emit_progress("validating", "Finalizing split PDF...", 90)

        return ConverterResult(
            output_path=out_path,
            output_filename=out_name,
            output_extension=".pdf",
            output_mime_type="application/pdf",
            metadata={"selectedPages": selected_count, "sourcePages": total_pages},
        )

    if mode == "all":
        out_name = derive_output_filename(
            custom_name, src_spec.filename, "_pages", ".zip"
        )
        out_path = ctx.sandbox.safe_output_path(out_name)

        total_pages = await asyncio.to_thread(
            _split_all_sync, src_path, ctx.sandbox.scratch_dir, out_path
        )
        await ctx.check_cancelled()
        await ctx.emit_progress("validating", "Finalizing split archive...", 90)

        return ConverterResult(
            output_path=out_path,
            output_filename=out_name,
            output_extension=".zip",
            output_mime_type="application/zip",
            metadata={"pageFiles": total_pages, "sourcePages": total_pages},
        )

    raise PermanentJobError("VALIDATION_ERROR", f"Unsupported split mode: {mode!r}")
