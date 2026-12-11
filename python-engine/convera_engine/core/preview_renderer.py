"""Paginated Redis-cached preview renderer for PDF, Word, PPT, Excel, ZIP, Images."""

from __future__ import annotations

import asyncio
import contextlib
import io
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import structlog
from lxml import etree
from PIL import Image, ImageOps

from convera_engine.config import EngineConfig
from convera_engine.core.crypto import decrypt_aes_gcm
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.sandbox import JobSandbox
from convera_engine.libreoffice.runner import LibreOfficeRunner
from convera_engine.libreoffice.warm_pool import get_warm_libreoffice_pool
from convera_engine.security.validators import validate_ooxml_zip_safety
from convera_engine.storage.cloudinary_client import StorageClient

logger = structlog.get_logger(__name__)

DEFAULT_PREVIEW_BATCH_SIZE = 10
MAX_PREVIEW_PAGES = 200
OFFICE_EXTENSIONS = frozenset({".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".csv"})
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})


def _render_pdf_slice_to_webp_bytes(
    pdf_path: Path,
    *,
    start_idx: int,
    end_idx: int,
    page_number_base: int = 1,
    dpi: float = 125.0,
    max_dim_px: float = 1120.0,
) -> tuple[list[tuple[int, bytes, int, int]], int]:
    """Rasterize `[start_idx, end_idx)` pages of `pdf_path` onto white RGB canvases."""
    doc = pdfium.PdfDocument(str(pdf_path))
    pages_out: list[tuple[int, bytes, int, int]] = []
    try:
        total_pages = len(doc)
        if total_pages <= 0:
            raise PermanentJobError("CORRUPT_INPUT", "Document contains zero previewable pages.")
        lo = max(0, start_idx)
        hi = min(total_pages, end_idx)

        for idx in range(lo, hi):
            page = doc[idx]
            try:
                w_pt, h_pt = page.get_size()
                scale = min(dpi / 72.0, max_dim_px / max(float(w_pt), float(h_pt), 1.0))
                scale = max(0.25, scale)
                try:
                    bmp = page.render(scale=scale, fill_color=(255, 255, 255, 255))
                except TypeError:
                    bmp = page.render(scale=scale)
                try:
                    raw = bmp.to_pil()
                    if raw.mode in ("RGBA", "LA") or "transparency" in raw.info:
                        rgba = raw.convert("RGBA")
                        canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                        rgb = Image.alpha_composite(canvas, rgba).convert("RGB")
                    else:
                        rgb = raw.convert("RGB")
                    buf = io.BytesIO()
                    rgb.save(buf, format="WEBP", quality=84, method=2)
                    page_num = page_number_base + (idx - lo)
                    pages_out.append((page_num, buf.getvalue(), rgb.width, rgb.height))
                    rgb.close()
                finally:
                    bmp.close()
            finally:
                page.close()
    finally:
        doc.close()

    return (pages_out, total_pages)


def _slice_pptx_for_preview(
    src_path: Path,
    dst_path: Path,
    from_slide: int,
    to_slide: int,
) -> tuple[Path, int]:
    """Keep only `[from_slide .. to_slide]` slides in ppt/presentation.xml for fast rendering."""
    safe_parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        dtd_validation=False,
        huge_tree=False,
    )
    with zipfile.ZipFile(src_path, "r") as zin:
        if "ppt/presentation.xml" not in zin.namelist():
            return (src_path, to_slide)
        root = etree.fromstring(zin.read("ppt/presentation.xml"), parser=safe_parser)
        sld_ids = root.xpath(".//*[local-name()='sldId']")
        total_slides = len(sld_ids)
        lo = max(0, from_slide - 1)
        hi = min(total_slides, to_slide)
        if lo == 0 and hi >= total_slides:
            return (src_path, total_slides)

        keep_nodes = set(sld_ids[lo:hi])
        for node in sld_ids:
            if node not in keep_nodes:
                parent = node.getparent()
                if parent is not None:
                    parent.remove(node)

        trimmed_xml = etree.tostring(
            root, xml_declaration=True, encoding="UTF-8", standalone=True
        )
        dst_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dst_path, "w", compression=zipfile.ZIP_STORED) as zout:
            for info in zin.infolist():
                payload = (
                    trimmed_xml
                    if info.filename == "ppt/presentation.xml"
                    else zin.read(info.filename)
                )
                zout.writestr(info.filename, payload)
        return (dst_path, total_slides)


def _extract_zip_image_slice(
    zip_path: Path,
    *,
    from_page: int,
    to_page: int,
) -> tuple[list[tuple[int, bytes, int, int]], int]:
    """Extract and normalize `[from_page .. to_page]` image entries from a ZIP archive."""
    pages_out: list[tuple[int, bytes, int, int]] = []
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            entries = [
                info
                for info in zf.infolist()
                if not info.is_dir()
                and Path(info.filename).suffix.lower() in IMAGE_EXTENSIONS
                and not info.filename.startswith("__MACOSX/")
            ]
            entries.sort(key=lambda i: i.filename)
            total_images = len(entries)
            if total_images <= 0:
                raise PermanentJobError(
                    "CORRUPT_INPUT", "ZIP archive contains no previewable images."
                )

            lo = max(0, from_page - 1)
            hi = min(total_images, to_page)
            for offset, info in enumerate(entries[lo:hi]):
                if info.file_size > 40 * 1024 * 1024:
                    continue
                raw_bytes = io.BytesIO(zf.read(info.filename))
                with Image.open(raw_bytes) as im:
                    oriented = ImageOps.exif_transpose(im)
                    if oriented.mode in ("RGBA", "LA") or "transparency" in oriented.info:
                        rgba = oriented.convert("RGBA")
                        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                        rgb = Image.alpha_composite(bg, rgba).convert("RGB")
                    else:
                        rgb = oriented.convert("RGB")
                    if rgb.width > 1200 or rgb.height > 1200:
                        scale = 1200.0 / max(rgb.width, rgb.height)
                        rgb = rgb.resize(
                            (max(1, int(rgb.width * scale)), max(1, int(rgb.height * scale))),
                            Image.LANCZOS,
                        )
                    out_buf = io.BytesIO()
                    rgb.save(out_buf, format="WEBP", quality=84, method=2)
                    pages_out.append((lo + offset + 1, out_buf.getvalue(), rgb.width, rgb.height))
                    rgb.close()
    except zipfile.BadZipFile as exc:
        raise PermanentJobError("CORRUPT_INPUT", f"Corrupt ZIP archive: {exc}") from exc

    return (pages_out, total_images)


def _normalize_single_image_to_webp_bytes(
    src_path: Path,
) -> tuple[list[tuple[int, bytes, int, int]], int]:
    with Image.open(src_path) as im:
        oriented = ImageOps.exif_transpose(im)
        if oriented.mode in ("RGBA", "LA") or "transparency" in oriented.info:
            rgba = oriented.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            rgb = Image.alpha_composite(bg, rgba).convert("RGB")
        else:
            rgb = oriented.convert("RGB")
        out_buf = io.BytesIO()
        rgb.save(out_buf, format="WEBP", quality=86, method=2)
        dims = (rgb.width, rgb.height)
        rgb.close()
    return ([(1, out_buf.getvalue(), dims[0], dims[1])], 1)


def _prepare_unlocked_pdf(src_path: Path, scratch_dir: Path, password: str | None) -> Path:
    """Inspect PDF encryption; decrypt cleanly inside sandbox when authorized."""
    try:
        with pikepdf.open(src_path) as pdf:
            if not pdf.is_encrypted:
                return src_path
    except pikepdf.PasswordError:
        if not password:
            raise PermanentJobError(
                "PASSWORD_REQUIRED",
                "This PDF is password protected. Enter the password to preview.",
            ) from None

    if not password:
        try:
            with pikepdf.open(src_path, password="") as pdf:
                out_pdf = scratch_dir / "unlocked.pdf"
                pdf.save(out_pdf)
                return out_pdf
        except pikepdf.PasswordError:
            raise PermanentJobError(
                "PASSWORD_REQUIRED",
                "This PDF is password protected. Enter the password to preview.",
            ) from None

    try:
        with pikepdf.open(src_path, password=password) as pdf:
            out_pdf = scratch_dir / "unlocked.pdf"
            pdf.save(out_pdf)
            return out_pdf
    except pikepdf.PasswordError as exc:
        raise PermanentJobError(
            "INVALID_PASSWORD", "Incorrect password for this protected PDF."
        ) from exc


async def render_local_file_preview_pages(
    *,
    src_path: Path,
    scratch_dir: Path,
    ext: str,
    from_page: int = 1,
    to_page: int | None = None,
    upto_pages: int = DEFAULT_PREVIEW_BATCH_SIZE,
    password: str | None = None,
) -> tuple[list[tuple[int, bytes, int, int]], int, bool]:
    """Render `[from_page .. to_page]` WebP buffers; returns `(pages, total_pages, has_more)`."""
    scratch_dir.mkdir(parents=True, exist_ok=True)
    start_p = max(1, min(MAX_PREVIEW_PAGES, int(from_page)))
    resolved_to = int(to_page) if to_page is not None else int(upto_pages)
    end_p = max(start_p, min(MAX_PREVIEW_PAGES, resolved_to))

    if ext == ".pdf":
        unlocked_pdf = await asyncio.to_thread(
            _prepare_unlocked_pdf, src_path, scratch_dir, password
        )
        pages, total_pages = await asyncio.to_thread(
            _render_pdf_slice_to_webp_bytes,
            unlocked_pdf,
            start_idx=start_p - 1,
            end_idx=end_p,
            page_number_base=start_p,
        )
        last_rendered = pages[-1][0] if pages else end_p
        has_more = total_pages > last_rendered and last_rendered < MAX_PREVIEW_PAGES
        return (pages, total_pages, has_more)

    if ext in OFFICE_EXTENSIONS:
        if ext in {".docx", ".pptx", ".xlsx"}:
            validate_ooxml_zip_safety(src_path, ext)

        render_input = src_path
        known_total_pages: int | None = None
        filter_opts: list[str] | None = None

        if ext == ".pptx":
            sliced_path = scratch_dir / f"slice_{start_p}_{end_p}.pptx"
            render_input, known_total_pages = await asyncio.to_thread(
                _slice_pptx_for_preview, src_path, sliced_path, start_p, end_p
            )
            lo_pdf = scratch_dir / f"preview_{start_p}_{end_p}.pdf"
        else:
            # Probe one extra page past end_p so we detect whether further pages remain
            filter_opts = [f"PageRange={start_p}-{end_p + 1}"]
            lo_pdf = scratch_dir / f"preview_{start_p}_{end_p}.pdf"

        warm_pool = get_warm_libreoffice_pool()
        ok = await warm_pool.convert_to_pdf(
            render_input, lo_pdf, timeout_seconds=45, filter_options=filter_opts
        )
        if not ok:
            runner = LibreOfficeRunner(timeout_seconds=60)
            lo_pdf = await runner.convert(
                render_input,
                scratch_dir / f"lo_prev_{start_p}_{end_p}",
                "pdf",
                profile_base_dir=scratch_dir,
            )

        requested_count = end_p - start_p + 1
        pages, pdf_pages = await asyncio.to_thread(
            _render_pdf_slice_to_webp_bytes,
            lo_pdf,
            start_idx=0,
            end_idx=requested_count,
            page_number_base=start_p,
        )
        last_rendered = pages[-1][0] if pages else end_p
        if known_total_pages is not None:
            total_pages = known_total_pages
            has_more = total_pages > last_rendered and last_rendered < MAX_PREVIEW_PAGES
        else:
            has_more = pdf_pages > len(pages) and last_rendered < MAX_PREVIEW_PAGES
            actual_end = start_p + pdf_pages - 1
            total_pages = actual_end if not has_more else max(actual_end, last_rendered + 1)
        return (pages, total_pages, has_more)

    if ext == ".zip":
        pages, total_pages = await asyncio.to_thread(
            _extract_zip_image_slice, src_path, from_page=start_p, to_page=end_p
        )
        last_rendered = pages[-1][0] if pages else end_p
        has_more = total_pages > last_rendered and last_rendered < MAX_PREVIEW_PAGES
        return (pages, total_pages, has_more)

    if ext in IMAGE_EXTENSIONS:
        pages, total_pages = await asyncio.to_thread(
            _normalize_single_image_to_webp_bytes, src_path
        )
        return (pages, total_pages, False)

    raise PermanentJobError(
        "UNSUPPORTED_FORMAT",
        f"In-app preview is not available for {ext or 'this'} files yet.",
    )


async def prewarm_local_preview_cache(
    *,
    job_id: str,
    local_path: Path,
    ext: str,
    scratch_dir: Path,
    events: Any,
    worker_queue_name: str,
) -> None:
    """Best-effort local Redis preview cache warm-up right after conversion finishes."""
    if not hasattr(events, "publish_preview_result"):
        return
    if ext in OFFICE_EXTENSIONS and worker_queue_name != "convert-office":
        return
    with contextlib.suppress(Exception):
        prev_dir = scratch_dir / "prewarm_preview"
        pages, total_pages, has_more = await render_local_file_preview_pages(
            src_path=local_path,
            scratch_dir=prev_dir,
            ext=ext,
            from_page=1,
            to_page=DEFAULT_PREVIEW_BATCH_SIZE,
        )
        page_meta = [
            {"pageNumber": p_num, "width": w_px, "height": h_px}
            for p_num, _b, w_px, h_px in pages
        ]
        manifest = {
            "kind": "pages",
            "pageCount": len(page_meta),
            "totalPages": total_pages,
            "hasMore": has_more,
            "truncated": total_pages > MAX_PREVIEW_PAGES,
            "pages": page_meta,
        }
        page_blobs = {p_num: blob for p_num, blob, _w, _h in pages}
        await events.publish_preview_result(
            job_id=job_id,
            reply_key="",
            manifest_key=f"convera:preview:v2:manifest:{job_id}",
            manifest=manifest,
            page_blobs=page_blobs,
            reply_payload={"ok": True, "manifest": manifest},
            ttl_seconds=3600,
        )


async def run_preview_render_job(
    job_data: dict[str, Any],
    *,
    config: EngineConfig,
    storage: StorageClient,
    events: Any,
) -> dict[str, Any]:
    """Download completed output, render requested page slice to WebP, and update Redis cache."""
    started = time.monotonic()
    job_id = str(job_data.get("jobId", ""))
    device_id = str(job_data.get("deviceId", ""))
    ext = str(job_data.get("extension", ".pdf")).lower()
    signed_url = str(job_data.get("signedUrl", ""))
    reply_key = str(job_data.get("replyKey", ""))
    manifest_key = str(job_data.get("manifestKey", "")) or None
    from_page = int(job_data.get("fromPage", 1) or 1)
    to_page_raw = job_data.get("toPage")
    upto_pages = int(
        job_data.get("uptoPages", DEFAULT_PREVIEW_BATCH_SIZE) or DEFAULT_PREVIEW_BATCH_SIZE
    )
    to_page = int(to_page_raw) if to_page_raw is not None else upto_pages
    enc_password = job_data.get("encryptedPassword")

    async def _send_reply(
        payload: dict[str, Any],
        *,
        cache_manifest: dict[str, Any] | None = None,
        page_blobs: dict[int, bytes] | None = None,
    ) -> None:
        if hasattr(events, "publish_preview_result"):
            await events.publish_preview_result(
                job_id=job_id,
                reply_key=reply_key,
                manifest_key=manifest_key if cache_manifest is not None else None,
                manifest=cache_manifest,
                page_blobs=page_blobs,
                reply_payload=payload,
                ttl_seconds=3600,
            )

    try:
        if not job_id or not device_id or not signed_url:
            raise PermanentJobError("MALFORMED_PREVIEW_JOB", "Missing preview job payload fields.")

        password: str | None = None
        if isinstance(enc_password, str) and enc_password:
            password = decrypt_aes_gcm(enc_password, config.job_payload_encryption_key)

        preview_token = uuid.uuid4().hex[:10]
        async with JobSandbox(config.temp_work_dir, f"prev_{job_id}_{preview_token}") as sandbox:
            src_path = sandbox.safe_input_path(f"source{ext}")
            await storage.download_to_path(signed_url, src_path)

            pages, total_pages, has_more = await render_local_file_preview_pages(
                src_path=src_path,
                scratch_dir=sandbox.scratch_dir,
                ext=ext,
                from_page=from_page,
                to_page=to_page,
                password=password,
            )

            page_meta = [
                {"pageNumber": p_num, "width": w_px, "height": h_px}
                for p_num, _b, w_px, h_px in pages
            ]
            manifest = {
                "kind": "pages",
                "pageCount": len(page_meta),
                "totalPages": total_pages,
                "hasMore": has_more,
                "truncated": total_pages > MAX_PREVIEW_PAGES,
                "pages": page_meta,
            }
            page_blobs = {p_num: blob for p_num, blob, _w, _h in pages}
            cache_payload = None if password else manifest
            await _send_reply(
                {"ok": True, "manifest": manifest},
                cache_manifest=cache_payload,
                page_blobs=page_blobs,
            )

            duration_ms = int((time.monotonic() - started) * 1000)
            logger.info(
                "preview_render_completed",
                job_id=job_id,
                extension=ext,
                from_page=from_page,
                to_page=to_page,
                page_count=len(page_meta),
                total_pages=total_pages,
                duration_ms=duration_ms,
            )
            return manifest
    except PermanentJobError as exc:
        logger.warning("preview_render_failed", job_id=job_id, code=exc.code)
        await _send_reply({"ok": False, "errorCode": exc.code, "message": exc.message})
        return {"ok": False, "errorCode": exc.code}
    except Exception as exc:
        logger.exception("preview_render_unexpected_error", job_id=job_id)
        await _send_reply(
            {
                "ok": False,
                "errorCode": "PREVIEW_FAILED",
                "message": "Unable to render preview for this document.",
            }
        )
        return {"ok": False, "errorCode": "PREVIEW_FAILED", "error": str(exc)}
