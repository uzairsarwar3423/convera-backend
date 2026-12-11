"""Tool 4: Production PowerPoint to PDF (`ppt-to-pdf`) engine with preflight QA & warm UNO."""

from __future__ import annotations

import shutil
import subprocess
import time
import uuid
import zipfile
from functools import lru_cache
from pathlib import Path

import numpy as np
import pikepdf
import pypdfium2 as pdfium
import structlog
from lxml import etree

from convera_engine.converters.common import derive_output_filename
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult
from convera_engine.libreoffice.runner import LibreOfficeRunner
from convera_engine.libreoffice.warm_pool import get_warm_libreoffice_pool
from convera_engine.security.validators import validate_ooxml_zip_safety, validate_output_file

logger = structlog.get_logger(__name__)

MAX_PPTX_SLIDES = 200

SAFE_XML_PARSER = etree.XMLParser(
    resolve_entities=False,
    no_network=True,
    dtd_validation=False,
    huge_tree=False,
)

MACRO_PREFIXES = ("ppt/vbaproject.bin", "ppt/vbadata.xml", "ppt/activex/")
EXTERNAL_RISK_REL_TYPES = ("oleobject", "frame", "subdocument", "attachedtemplate")
THEME_FONT_TOKENS = frozenset({"+mn-lt", "+mj-lt", "+mn-ea", "+mj-ea", "+mn-cs", "+mj-cs", ""})
EMU_PER_PT = 12700.0


@lru_cache(maxsize=1)
def _get_installed_font_families() -> frozenset[str]:
    """Query container fontconfig once per worker process for fast font substitution audits."""
    fc_list = shutil.which("fc-list")
    if not fc_list:
        return frozenset()
    try:
        proc = subprocess.run(
            [fc_list, ":", "family"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode != 0:
            return frozenset()
        families: set[str] = set()
        for line in proc.stdout.splitlines():
            for part in line.split(","):
                name = part.strip().lower()
                if name:
                    families.add(name)
        return frozenset(families)
    except Exception:
        return frozenset()


def _preflight_and_sanitize_pptx(
    src_path: Path,
    scratch_dir: Path,
) -> tuple[Path, dict[str, object]]:
    """Validate PPTX structure, block macros/bombs, audit fonts, and strip risky external rels."""
    validate_ooxml_zip_safety(src_path, ".pptx")

    expected_slides = 0
    visible_slides = 0
    slide_w_pt = 960.0
    slide_h_pt = 540.0
    referenced_fonts: set[str] = set()
    stripped_count = 0

    try:
        with zipfile.ZipFile(src_path, "r") as zin:
            names = zin.namelist()
            lower_map = {n.lower(): n for n in names}

            for low_name in lower_map:
                if low_name in MACRO_PREFIXES[:2] or low_name.startswith(MACRO_PREFIXES[2]):
                    raise PermanentJobError(
                        "UNSUPPORTED_FORMAT",
                        "Macro-enabled or ActiveX PowerPoint files are not permitted.",
                    )

            if "ppt/presentation.xml" not in lower_map:
                raise PermanentJobError(
                    "INVALID_FILE_FORMAT", "PPTX archive missing ppt/presentation.xml."
                )

            try:
                pres_root = etree.fromstring(
                    zin.read(lower_map["ppt/presentation.xml"]), parser=SAFE_XML_PARSER
                )
            except etree.XMLSyntaxError as exc:
                raise PermanentJobError(
                    "CORRUPT_INPUT", f"Corrupt ppt/presentation.xml: {exc}"
                ) from exc

            sld_sz = pres_root.xpath(".//*[local-name()='sldSz']")
            if sld_sz:
                cx = int(sld_sz[0].attrib.get("cx", "12192000"))
                cy = int(sld_sz[0].attrib.get("cy", "6858000"))
                slide_w_pt = round(cx / EMU_PER_PT, 2)
                slide_h_pt = round(cy / EMU_PER_PT, 2)

            sld_ids = pres_root.xpath(".//*[local-name()='sldId']")
            expected_slides = len(sld_ids)
            if expected_slides <= 0:
                raise PermanentJobError("CORRUPT_INPUT", "Presentation contains zero slides.")
            if expected_slides > MAX_PPTX_SLIDES:
                raise PermanentJobError(
                    "PAGE_LIMIT_EXCEEDED",
                    f"Presentation exceeds maximum {MAX_PPTX_SLIDES} slides ({expected_slides}).",
                )

            # Collect slide-level visibility & font families cleanly
            slide_xml_names = sorted(
                n
                for low, n in lower_map.items()
                if low.startswith("ppt/slides/slide") and low.endswith(".xml")
            )
            hidden_slides = 0
            for s_name in slide_xml_names:
                try:
                    s_root = etree.fromstring(zin.read(s_name), parser=SAFE_XML_PARSER)
                except etree.XMLSyntaxError as exc:
                    raise PermanentJobError(
                        "CORRUPT_INPUT", f"Corrupt slide XML ({Path(s_name).name}): {exc}"
                    ) from exc
                if str(s_root.attrib.get("show", "1")).strip() == "0":
                    hidden_slides += 1
                font_xpath = (
                    ".//*[local-name()='latin' or local-name()='ea' "
                    "or local-name()='cs']/@typeface"
                )
                for tf_val in s_root.xpath(font_xpath):
                    font_name = str(tf_val).strip()
                    if font_name.lower() not in THEME_FONT_TOKENS:
                        referenced_fonts.add(font_name)

            for th_low, th_name in lower_map.items():
                if th_low.startswith("ppt/theme/theme") and th_low.endswith(".xml"):
                    try:
                        th_root = etree.fromstring(zin.read(th_name), parser=SAFE_XML_PARSER)
                    except etree.XMLSyntaxError:
                        continue
                    theme_font_xpath = (
                        ".//*[local-name()='majorFont' or local-name()='minorFont']"
                        "/*[local-name()='latin' or local-name()='ea'"
                        " or local-name()='cs']/@typeface"
                    )
                    for tf_val in th_root.xpath(theme_font_xpath):
                        font_name = str(tf_val).strip()
                        if font_name.lower() not in THEME_FONT_TOKENS:
                            referenced_fonts.add(font_name)

            visible_slides = max(1, expected_slides - hidden_slides)

            rels_to_clean: dict[str, bytes] = {}
            for name in names:
                if not name.lower().endswith(".rels"):
                    continue
                raw_rels = zin.read(name)
                try:
                    rels_root = etree.fromstring(raw_rels, parser=SAFE_XML_PARSER)
                except etree.XMLSyntaxError:
                    continue

                removed = False
                for rel in list(rels_root):
                    target_mode = str(rel.attrib.get("TargetMode", "")).lower()
                    rel_type = str(rel.attrib.get("Type", "")).lower()
                    target_val = str(rel.attrib.get("Target", "")).lower()
                    is_hyperlink = rel_type.endswith("/hyperlink")
                    if (
                        target_mode == "external"
                        and not is_hyperlink
                        and (
                            any(tok in rel_type for tok in EXTERNAL_RISK_REL_TYPES)
                            or target_val.startswith(("http://", "https://", "file://", "\\\\"))
                        )
                    ):
                        rels_root.remove(rel)
                        removed = True
                        stripped_count += 1
                if removed:
                    rels_to_clean[name] = etree.tostring(
                        rels_root, xml_declaration=True, encoding="UTF-8"
                    )

            render_path = src_path
            if rels_to_clean:
                render_path = scratch_dir / f"sanitized_{uuid.uuid4().hex[:8]}.pptx"
                with zipfile.ZipFile(
                    render_path, "w", compression=zipfile.ZIP_DEFLATED
                ) as zout:
                    for info in zin.infolist():
                        payload = rels_to_clean.get(info.filename)
                        if payload is None:
                            payload = zin.read(info.filename)
                        zout.writestr(info, payload)
    except zipfile.BadZipFile as exc:
        raise PermanentJobError("CORRUPT_INPUT", f"Corrupt PPTX archive: {exc}") from exc

    installed = _get_installed_font_families()
    missing_fonts = (
        sorted(f for f in referenced_fonts if f.lower() not in installed)[:15]
        if installed
        else []
    )

    stats: dict[str, object] = {
        "slides": expected_slides,
        "visibleSlides": visible_slides,
        "slideSizePt": [slide_w_pt, slide_h_pt],
        "isPortrait": slide_h_pt > slide_w_pt,
        "missingFonts": missing_fonts,
        "strippedExternalRels": stripped_count,
    }
    return (render_path, stats)


def _validate_legacy_ppt(src_path: Path) -> dict[str, object]:
    """Verify legacy OLE2 .ppt binary signature & non-empty payload."""
    size = src_path.stat().st_size if src_path.is_file() else 0
    if size < 512:
        raise PermanentJobError("CORRUPT_INPUT", "PowerPoint (.ppt) file is empty or truncated.")
    with src_path.open("rb") as fh:
        header = fh.read(8)
    if header != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise PermanentJobError("INVALID_FILE_FORMAT", "Invalid legacy .ppt OLE2 header.")
    return {"legacyFormat": True}


def _inspect_generated_ppt_pdf(
    pdf_path: Path,
    *,
    expected_visible_slides: int | None,
    expected_size_pt: list[float] | None,
    include_notes: bool,
) -> dict[str, object]:
    """Verify generated PDF opens cleanly, matches slide count & geometry, and flags blanks."""
    with pikepdf.open(pdf_path) as pdf:
        page_count = len(pdf.pages)
        if page_count <= 0:
            raise PermanentJobError("CONVERSION_FAILED", "Generated PDF has zero pages.")
        mb = pdf.pages[0].mediabox
        pdf_w_pt = round(float(mb[2]) - float(mb[0]), 2)
        pdf_h_pt = round(float(mb[3]) - float(mb[1]), 2)

        candidate_blank_indices: list[int] = []
        for idx, page in enumerate(pdf.pages):
            has_contents = "/Contents" in page and page.get("/Contents") is not None
            res = page.get("/Resources")
            has_xobj = bool(res and "/XObject" in res and len(res["/XObject"]) > 0)
            if not has_contents and not has_xobj:
                candidate_blank_indices.append(idx)

    if expected_visible_slides and not include_notes and page_count < expected_visible_slides:
        raise PermanentJobError(
            "CONVERSION_FAILED",
            f"PDF output truncated: expected {expected_visible_slides} slide(s), got {page_count}.",
        )

    doc = pdfium.PdfDocument(str(pdf_path))
    confirmed_blank_pages: list[int] = []
    try:
        if len(doc) <= 0:
            raise PermanentJobError("CONVERSION_FAILED", "PDFium failed to open generated PDF.")
        first_page = doc[0]
        try:
            _ = first_page.get_size()
        finally:
            first_page.close()

        for b_idx in candidate_blank_indices[:10]:
            if b_idx >= len(doc):
                continue
            pg = doc[b_idx]
            try:
                bmp = pg.render(scale=0.35, fill_color=(255, 255, 255, 255))
            except TypeError:
                bmp = pg.render(scale=0.35)
            try:
                arr = np.asarray(bmp.to_pil().convert("L"), dtype=np.uint8)
                if float(np.std(arr)) < 0.8:
                    confirmed_blank_pages.append(b_idx + 1)
            finally:
                bmp.close()
                pg.close()
    finally:
        doc.close()

    size_match = True
    if expected_size_pt and not include_notes:
        size_match = (
            abs(pdf_w_pt - float(expected_size_pt[0])) <= 4.0
            and abs(pdf_h_pt - float(expected_size_pt[1])) <= 4.0
        )

    return {
        "pages": page_count,
        "pdfSizePt": [pdf_w_pt, pdf_h_pt],
        "pageParity": (
            True
            if expected_visible_slides is None or include_notes
            else page_count == expected_visible_slides
        ),
        "dimensionParity": size_match,
        "blankPagesDetected": confirmed_blank_pages,
    }


async def convert_ppt_to_pdf(ctx: ConverterContext) -> ConverterResult:
    """Export .pptx / .ppt slide decks into layout-preserved PDF documents."""
    started = time.monotonic()
    src_spec = ctx.inputs[0]
    if src_spec.local_path is None:
        raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local PowerPoint presentation.")

    include_notes = bool(ctx.options.get("includeNotes", False))
    ext = src_spec.extension.lower()

    await ctx.emit_progress("converting", "Validating PowerPoint presentation...", 16)
    preflight_stats: dict[str, object]
    if ext == ".pptx":
        render_input_path, preflight_stats = _preflight_and_sanitize_pptx(
            src_spec.local_path, ctx.sandbox.scratch_dir
        )
    elif ext == ".ppt":
        render_input_path = src_spec.local_path
        preflight_stats = _validate_legacy_ppt(src_spec.local_path)
    else:
        raise PermanentJobError("INVALID_FILE_FORMAT", f"Unsupported presentation format: {ext!r}")

    out_name = derive_output_filename(
        ctx.options.get("outputFilename"), src_spec.filename, "", ".pdf"
    )
    out_path = ctx.sandbox.safe_output_path(out_name)

    await ctx.check_cancelled()
    await ctx.emit_progress("converting", "Rendering slides to PDF...", 34)

    filter_opts = ["ExportNotesPages=true"] if include_notes else None
    engine_used = "warm_unoserver"
    warm_pool = get_warm_libreoffice_pool()
    warm_ok = await warm_pool.convert_to_pdf(
        render_input_path,
        out_path,
        timeout_seconds=120,
        output_filter="impress_pdf_Export",
        filter_options=filter_opts,
    )

    if not warm_ok:
        engine_used = "isolated_libreoffice"
        target_format = (
            'pdf:impress_pdf_Export:{"ExportNotesPages":{"type":"boolean","value":"true"}}'
            if include_notes
            else "pdf:impress_pdf_Export"
        )
        runner = LibreOfficeRunner(timeout_seconds=150)
        generated = await runner.convert(
            render_input_path,
            ctx.sandbox.scratch_dir / "lo_out",
            target_format,
            profile_base_dir=ctx.sandbox.scratch_dir,
        )
        shutil.move(str(generated), str(out_path))

    await ctx.emit_progress("converting", "Validating generated PDF...", 84)
    validate_output_file(out_path, ".pdf")

    pdf_stats = _inspect_generated_ppt_pdf(
        out_path,
        expected_visible_slides=(
            int(preflight_stats["visibleSlides"])
            if "visibleSlides" in preflight_stats
            else None
        ),
        expected_size_pt=(
            list(preflight_stats["slideSizePt"])  # type: ignore[arg-type]
            if "slideSizePt" in preflight_stats
            else None
        ),
        include_notes=include_notes,
    )

    duration_ms = int((time.monotonic() - started) * 1000)
    metadata: dict[str, object] = {
        "includeNotes": include_notes,
        "engine": engine_used,
        "durationMs": duration_ms,
        **preflight_stats,
        **pdf_stats,
    }

    logger.info(
        "ppt_to_pdf_completed",
        job_id=ctx.job_id,
        duration_ms=duration_ms,
        input_bytes=src_spec.local_path.stat().st_size,
        output_bytes=out_path.stat().st_size,
        **metadata,
    )

    return ConverterResult(
        output_path=out_path,
        output_filename=out_name,
        output_extension=".pdf",
        output_mime_type="application/pdf",
        metadata=metadata,
    )
