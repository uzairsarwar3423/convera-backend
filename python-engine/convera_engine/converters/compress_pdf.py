"""Tool 13: Compress PDF (`compress-pdf`) using pikepdf + Pillow (permissive, no AGPL)."""

from __future__ import annotations

import io
import shutil

import pikepdf
from PIL import Image

from convera_engine.converters.common import derive_output_filename
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult

PRESET_PARAMS = {
    "low": {"max_edge": None, "jpeg_quality": None},
    "balanced": {"max_edge": 1600, "jpeg_quality": 80},
    "maximum": {"max_edge": 1000, "jpeg_quality": 60},
}


def _recompress_image_xobject(
    pdf: pikepdf.Pdf,
    raw_obj: pikepdf.Stream,
    max_edge: int,
    jpeg_quality: int,
) -> bool:
    """Downsample and JPEG-recompress an opaque image XObject if smaller than original."""
    if raw_obj.get("/ImageMask") or "/SMask" in raw_obj or "/Mask" in raw_obj:
        return False

    try:
        pdf_img = pikepdf.PdfImage(raw_obj)
        if pdf_img.width < 64 or pdf_img.height < 64:
            return False
        pil_img = pdf_img.as_pil_image()
    except Exception:
        return False

    if pil_img.mode in {"RGBA", "LA"}:
        return False
    if pil_img.mode != "RGB":
        pil_img = pil_img.convert("RGB")

    longest = max(pil_img.width, pil_img.height)
    if longest > max_edge:
        scale = max_edge / longest
        new_size = (max(1, int(pil_img.width * scale)), max(1, int(pil_img.height * scale)))
        pil_img = pil_img.resize(new_size, Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    pil_img.save(buf, format="JPEG", quality=jpeg_quality, optimize=True)
    compressed_bytes = buf.getvalue()

    original_stream_len = len(raw_obj.read_raw_bytes())
    if len(compressed_bytes) >= original_stream_len:
        return False

    raw_obj.write(compressed_bytes, filter=pikepdf.Name("/DCTDecode"))
    if "/DecodeParms" in raw_obj:
        del raw_obj["/DecodeParms"]
    raw_obj[pikepdf.Name("/Width")] = pil_img.width
    raw_obj[pikepdf.Name("/Height")] = pil_img.height
    raw_obj[pikepdf.Name("/ColorSpace")] = pikepdf.Name("/DeviceRGB")
    raw_obj[pikepdf.Name("/BitsPerComponent")] = 8
    return True


async def convert_compress_pdf(ctx: ConverterContext) -> ConverterResult:
    """Compress a PDF using lossless stream optimization and optional image downsampling."""
    src_spec = ctx.inputs[0]
    if src_spec.local_path is None:
        raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local input file.")

    preset = str(ctx.options.get("preset", "balanced")).lower()
    if preset not in PRESET_PARAMS:
        raise PermanentJobError("VALIDATION_ERROR", f"Unsupported compression preset: {preset!r}")

    params = PRESET_PARAMS[preset]
    await ctx.emit_stage("compressing", f"Compressing PDF ({preset} preset)...")

    out_name = derive_output_filename(
        ctx.options.get("outputFilename"), src_spec.filename, "_compressed", ".pdf"
    )
    out_path = ctx.sandbox.safe_output_path(out_name)
    original_bytes = src_spec.local_path.stat().st_size

    recompressed_images = 0
    seen_xrefs: set[tuple[int, int]] = set()

    with pikepdf.open(src_spec.local_path) as pdf:
        pdf.remove_unreferenced_resources()

        if params["max_edge"] is not None and params["jpeg_quality"] is not None:
            max_edge = int(params["max_edge"])
            jpeg_quality = int(params["jpeg_quality"])
            for page in pdf.pages:
                await ctx.check_cancelled()
                for xobj in page.get_images().values():
                    objgen = xobj.objgen
                    if objgen in seen_xrefs:
                        continue
                    seen_xrefs.add(objgen)
                    if isinstance(xobj, pikepdf.Stream) and _recompress_image_xobject(
                        pdf, xobj, max_edge, jpeg_quality
                    ):
                        recompressed_images += 1

        pdf.save(
            out_path,
            compress_streams=True,
            recompress_flate=True,
            object_stream_mode=pikepdf.ObjectStreamMode.generate,
        )

    compressed_bytes = out_path.stat().st_size
    already_optimized = False
    if compressed_bytes >= original_bytes:
        shutil.copy2(src_spec.local_path, out_path)
        compressed_bytes = original_bytes
        already_optimized = True

    reduction_pct = (
        round((1 - (compressed_bytes / original_bytes)) * 100, 1) if original_bytes > 0 else 0.0
    )

    return ConverterResult(
        output_path=out_path,
        output_filename=out_name,
        output_extension=".pdf",
        output_mime_type="application/pdf",
        metadata={
            "preset": preset,
            "originalBytes": original_bytes,
            "compressedBytes": compressed_bytes,
            "reductionPercent": reduction_pct,
            "recompressedImages": recompressed_images,
            "alreadyOptimized": already_optimized,
        },
    )
