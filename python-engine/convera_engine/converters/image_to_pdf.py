"""Tool 7: High-performance Image to PDF (`image-to-pdf`) streaming & zero-copy pipeline."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

import img2pdf
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from convera_engine.converters.common import derive_output_filename
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult

register_heif_opener()

# Protect worker memory against decompression bombs while supporting 80+ MP scans/panoramas
Image.MAX_IMAGE_PIXELS = 85_000_000

PAGE_DIMENSIONS_PT = {
    "a4": (img2pdf.mm_to_pt(210), img2pdf.mm_to_pt(297)),
    "letter": (img2pdf.in_to_pt(8.5), img2pdf.in_to_pt(11.0)),
}

MARGIN_PT = {
    "none": 0.0,
    "small": img2pdf.mm_to_pt(10),
    "medium": img2pdf.mm_to_pt(20),
}

_DIRECT_JPEG_MODES = frozenset({"RGB", "L", "CMYK"})
_DIRECT_PNG_MODES = frozenset({"RGB", "L", "1"})
_EXIF_ORIENTATION_TAG = 274
_LOOP_SEMAPHORES: dict[int, asyncio.Semaphore] = {}


def _get_prep_semaphore() -> asyncio.Semaphore:
    """Bound concurrent Pillow decodes worker-wide per running asyncio event loop."""
    loop_id = id(asyncio.get_running_loop())
    sem = _LOOP_SEMAPHORES.get(loop_id)
    if sem is None:
        sem = asyncio.Semaphore(min(4, max(2, os.cpu_count() or 2)))
        _LOOP_SEMAPHORES[loop_id] = sem
    return sem


def _prepare_image_file(
    idx: int,
    src_path: Path,
    scratch_dir: Path,
    *,
    force_normalize: bool = False,
    require_upright: bool = False,
) -> tuple[Path, int, int]:
    """Inspect header and pass directly when PDF-compatible, or normalize off-loop to scratch."""
    try:
        with Image.open(src_path) as img:
            raw_w, raw_h = img.size
            if raw_w <= 0 or raw_h <= 0:
                raise PermanentJobError(
                    "CORRUPT_INPUT", f"Image {src_path.name} has invalid dimensions."
                )

            exif = img.getexif()
            orientation = int(exif.get(_EXIF_ORIENTATION_TAG, 1) or 1) if exif else 1
            disp_w, disp_h = (raw_h, raw_w) if orientation in {5, 6, 7, 8} else (raw_w, raw_h)
            has_alpha = img.mode in {"RGBA", "LA", "PA"} or (
                img.mode == "P" and "transparency" in img.info
            )
            is_animated = bool(getattr(img, "is_animated", False)) and (
                int(getattr(img, "n_frames", 1) or 1) > 1
            )

            # Fast zero-copy path: embed native JPEG/PNG without pixel decode or re-encoding.
            # Require upright orientation on fixed A4/Letter so PDF /Rotate never flips page box.
            allowed_orientations = {0, 1} if require_upright else {0, 1, 2, 3, 4, 5, 6, 7, 8}
            is_direct_jpeg = (
                img.format == "JPEG"
                and img.mode in _DIRECT_JPEG_MODES
                and not has_alpha
                and not is_animated
                and orientation in allowed_orientations
            )
            is_direct_png = (
                img.format == "PNG"
                and img.mode in _DIRECT_PNG_MODES
                and not has_alpha
                and not is_animated
                and orientation in {0, 1}
            )

            if not force_normalize and (is_direct_jpeg or is_direct_png):
                return src_path, disp_w, disp_h

            transposed = ImageOps.exif_transpose(img)
            if has_alpha or transposed.mode in {"RGBA", "LA", "PA"}:
                rgba = transposed.convert("RGBA")
                alpha_band = rgba.getchannel("A")
                min_alpha, _ = alpha_band.getextrema()
                if min_alpha == 255:
                    final_img = rgba.convert("RGB")
                else:
                    canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                    canvas.paste(rgba, mask=alpha_band)
                    final_img = canvas
            elif transposed.mode not in {"RGB", "L"}:
                final_img = transposed.convert("RGB")
            else:
                final_img = transposed

            out_w, out_h = final_img.size
            if img.format == "JPEG":
                norm_path = scratch_dir / f"norm_{idx:03d}.jpg"
                final_img.save(norm_path, format="JPEG", quality=94, subsampling=0)
            else:
                # compress_level=1 preserves 100% lossless pixels 3x-8x faster than optimize=True
                norm_path = scratch_dir / f"norm_{idx:03d}.png"
                final_img.save(norm_path, format="PNG", compress_level=1)
            return norm_path, out_w, out_h
    except PermanentJobError:
        raise
    except Image.DecompressionBombError as exc:
        raise PermanentJobError(
            "FILE_TOO_LARGE",
            f"Image {src_path.name} pixel dimensions exceed safe processing limits.",
        ) from exc
    except Exception as exc:
        raise PermanentJobError(
            "CORRUPT_INPUT",
            f"Failed to decode image {src_path.name}: {exc}",
        ) from exc


def _build_layout_fun(
    *,
    page_size: str,
    orientation: str,
    border_pt: float,
    sizes: list[tuple[int, int]],
) -> Any:
    if page_size == "fit":
        has_extreme_bounds = any(min(w, h) < 3 or max(w, h) > 14400 for w, h in sizes)
        if not has_extreme_bounds:
            return (
                img2pdf.get_layout_fun(border=(border_pt, border_pt))
                if border_pt > 0
                else img2pdf.default_layout_fun
            )
        # Fit extreme tiny (<3pt) or oversized (>14400pt) images safely into A4 bounds
        page_size = "a4"

    base_w, base_h = PAGE_DIMENSIONS_PT[page_size]
    if orientation == "auto":
        avg_landscape = sum(1 for w, h in sizes if w > h) > (len(sizes) / 2)
        target_size = (base_h, base_w) if avg_landscape else (base_w, base_h)
    elif orientation == "landscape":
        target_size = (base_h, base_w)
    else:
        target_size = (base_w, base_h)

    return img2pdf.get_layout_fun(
        pagesize=target_size,
        border=(border_pt, border_pt) if border_pt > 0 else None,
    )


def _assemble_pdf_to_disk(
    image_paths: list[Path],
    out_path: Path,
    *,
    layout_fun: Any,
) -> None:
    path_strs = [str(p) for p in image_paths]
    with out_path.open("wb") as out_fh:
        img2pdf.convert(
            path_strs,
            outputstream=out_fh,
            layout_fun=layout_fun,
            rotation=img2pdf.Rotation.ifvalid,
        )


async def convert_image_to_pdf(ctx: ConverterContext) -> ConverterResult:
    """Combine 1 to 30 ordered images into a PDF via zero-copy passthrough and streaming I/O."""
    page_size = str(ctx.options.get("pageSize", "fit")).lower()
    orientation = str(ctx.options.get("orientation", "auto")).lower()
    margin = str(ctx.options.get("margin", "none")).lower()

    if page_size not in {"fit", "a4", "letter"}:
        raise PermanentJobError("VALIDATION_ERROR", f"Unsupported pageSize: {page_size!r}")
    if orientation not in {"auto", "portrait", "landscape"}:
        raise PermanentJobError("VALIDATION_ERROR", f"Unsupported orientation: {orientation!r}")
    if margin not in MARGIN_PT:
        raise PermanentJobError("VALIDATION_ERROR", f"Unsupported margin: {margin!r}")

    await ctx.emit_progress("converting", f"Converting {len(ctx.inputs)} image(s) to PDF...", 30)
    out_name = derive_output_filename(
        ctx.options.get("outputFilename"), ctx.inputs[0].filename, "_images", ".pdf"
    )
    out_path = ctx.sandbox.safe_output_path(out_name)

    for item in ctx.inputs:
        if item.local_path is None:
            raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local image file.")

    # Bound worker-wide Pillow decoding/normalizing to prevent memory spikes under concurrency
    prep_sem = _get_prep_semaphore()

    async def _prep_indexed(idx: int, src: Path, force: bool = False) -> tuple[Path, int, int]:
        async with prep_sem:
            await ctx.check_cancelled()
            return await asyncio.to_thread(
                _prepare_image_file,
                idx,
                src,
                ctx.sandbox.scratch_dir,
                force_normalize=force,
                require_upright=(page_size != "fit"),
            )

    if len(ctx.inputs) == 1:
        prepared = [await _prep_indexed(0, ctx.inputs[0].local_path)]  # type: ignore[arg-type]
    else:
        prepared = list(
            await asyncio.gather(
                *[
                    _prep_indexed(i, item.local_path)  # type: ignore[arg-type]
                    for i, item in enumerate(ctx.inputs)
                ]
            )
        )

    await ctx.emit_progress("converting", "Assembling PDF document...", 72)
    border_pt = MARGIN_PT[margin]
    sizes = [(w, h) for _, w, h in prepared]
    layout_fun = _build_layout_fun(
        page_size=page_size,
        orientation=orientation,
        border_pt=border_pt,
        sizes=sizes,
    )

    try:
        await asyncio.to_thread(
            _assemble_pdf_to_disk,
            [p for p, _, _ in prepared],
            out_path,
            layout_fun=layout_fun,
        )
    except Exception:
        # Rare edge fallback: force Pillow normalization when direct container has odd EXIF/Profile
        prepared = list(
            await asyncio.gather(
                *[
                    _prep_indexed(i, item.local_path, True)  # type: ignore[arg-type]
                    for i, item in enumerate(ctx.inputs)
                ]
            )
        )
        sizes = [(w, h) for _, w, h in prepared]
        layout_fun = _build_layout_fun(
            page_size=page_size,
            orientation=orientation,
            border_pt=border_pt,
            sizes=sizes,
        )
        await asyncio.to_thread(
            _assemble_pdf_to_disk,
            [p for p, _, _ in prepared],
            out_path,
            layout_fun=layout_fun,
        )

    return ConverterResult(
        output_path=out_path,
        output_filename=out_name,
        output_extension=".pdf",
        output_mime_type="application/pdf",
        metadata={"imageCount": len(prepared), "pageSize": page_size},
    )
