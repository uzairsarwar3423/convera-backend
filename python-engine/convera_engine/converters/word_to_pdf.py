"""Tool 2: Word to PDF (`word-to-pdf`) engine with preflight security & warm LibreOffice."""

from __future__ import annotations

import shutil
import time
import uuid
import zipfile
from pathlib import Path

import pikepdf
import pypdfium2 as pdfium
import structlog
from lxml import etree

from convera_engine.converters.common import derive_output_filename
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult
from convera_engine.libreoffice.runner import LibreOfficeRunner
from convera_engine.libreoffice.warm_pool import get_warm_libreoffice_pool

logger = structlog.get_logger(__name__)

SAFE_XML_PARSER = etree.XMLParser(
    resolve_entities=False,
    no_network=True,
    dtd_validation=False,
    huge_tree=False,
)

MACRO_PART_NAMES = frozenset({"word/vbaproject.bin", "word/vbadata.xml"})
EXTERNAL_RISK_REL_TYPES = (
    "attachedtemplate",
    "subdocument",
    "oleobject",
    "frame",
)


def _preflight_and_sanitize_docx(
    src_path: Path, scratch_dir: Path
) -> tuple[Path, dict[str, object]]:
    """Validate DOCX XML integrity, block macros, and strip risky external links."""
    stats: dict[str, object] = {
        "hasLandscapeSection": False,
        "sectionCount": 1,
        "strippedExternalRels": 0,
    }

    try:
        with zipfile.ZipFile(src_path, "r") as zin:
            names = zin.namelist()
            lower_names = {n.lower(): n for n in names}

            for macro_part in MACRO_PART_NAMES:
                if macro_part in lower_names:
                    raise PermanentJobError(
                        "UNSUPPORTED_FORMAT",
                        "Macro-enabled Word documents containing VBA code are not allowed.",
                    )

            if "word/document.xml" not in lower_names:
                raise PermanentJobError("INVALID_FILE_FORMAT", "DOCX missing word/document.xml.")

            doc_xml_raw = zin.read(lower_names["word/document.xml"])
            try:
                doc_root = etree.fromstring(doc_xml_raw, parser=SAFE_XML_PARSER)
            except etree.XMLSyntaxError as exc:
                raise PermanentJobError(
                    "CORRUPT_INPUT", f"Corrupt DOCX XML structure: {exc}"
                ) from exc

            pg_sizes = doc_root.xpath(".//*[local-name()='pgSz']")
            if pg_sizes:
                stats["sectionCount"] = len(pg_sizes)
                for pg in pg_sizes:
                    orient_key = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}orient"
                    orient = str(pg.attrib.get(orient_key, "")).lower()
                    if orient == "landscape":
                        stats["hasLandscapeSection"] = True
                        break

            # Identify non-hyperlink external TargetMode="External" relationships to prevent SSRF
            rels_to_clean: dict[str, bytes] = {}
            stripped_count = 0
            for name in names:
                if not name.lower().endswith(".rels"):
                    continue
                raw_rels = zin.read(name)
                try:
                    rels_root = etree.fromstring(raw_rels, parser=SAFE_XML_PARSER)
                except etree.XMLSyntaxError:
                    continue

                removed_any = False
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
                        removed_any = True
                        stripped_count += 1
                if removed_any:
                    rels_to_clean[name] = etree.tostring(
                        rels_root, xml_declaration=True, encoding="UTF-8"
                    )

            if not rels_to_clean:
                return (src_path, stats)

            stats["strippedExternalRels"] = stripped_count
            sanitized_path = scratch_dir / f"sanitized_{uuid.uuid4().hex[:8]}.docx"
            with zipfile.ZipFile(sanitized_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
                for info in zin.infolist():
                    payload = rels_to_clean.get(info.filename)
                    if payload is None:
                        payload = zin.read(info.filename)
                    zout.writestr(info, payload)
            return (sanitized_path, stats)

    except zipfile.BadZipFile as exc:
        raise PermanentJobError("CORRUPT_INPUT", f"Corrupt DOCX archive: {exc}") from exc


def _inspect_generated_pdf(pdf_path: Path) -> int:
    """Verify LibreOffice output PDF opens in both pikepdf & PDFium and return page count."""
    with pikepdf.open(pdf_path) as pdf:
        page_count = len(pdf.pages)
        if page_count <= 0:
            raise PermanentJobError("CONVERSION_FAILED", "Generated PDF has zero pages.")

    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        if len(doc) <= 0:
            raise PermanentJobError("CONVERSION_FAILED", "PDFium failed to load converted PDF.")
        first_page = doc[0]
        try:
            _ = first_page.get_size()
        finally:
            first_page.close()
    finally:
        doc.close()

    return page_count


async def convert_word_to_pdf(ctx: ConverterContext) -> ConverterResult:
    """Convert .docx/.doc files to layout-preserved PDF via warm UNO or LibreOffice."""
    started = time.monotonic()
    src_spec = ctx.inputs[0]
    if src_spec.local_path is None:
        raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local Word document.")

    await ctx.emit_progress("converting", "Checking document...", 22)

    render_input_path = src_spec.local_path
    preflight_stats: dict[str, object] = {}
    if src_spec.extension.lower() == ".docx":
        render_input_path, preflight_stats = _preflight_and_sanitize_docx(
            src_spec.local_path, ctx.sandbox.scratch_dir
        )

    out_name = derive_output_filename(
        ctx.options.get("outputFilename"), src_spec.filename, "", ".pdf"
    )
    out_path = ctx.sandbox.safe_output_path(out_name)

    await ctx.check_cancelled()
    await ctx.emit_progress("converting", "Converting to PDF...", 34)

    engine_used = "warm_unoserver"
    warm_pool = get_warm_libreoffice_pool()
    warm_ok = await warm_pool.convert_to_pdf(render_input_path, out_path, timeout_seconds=100)

    if not warm_ok:
        engine_used = "isolated_libreoffice"
        runner = LibreOfficeRunner(timeout_seconds=120)
        generated = await runner.convert(
            render_input_path,
            ctx.sandbox.scratch_dir / "lo_out",
            "pdf:writer_pdf_Export",
            profile_base_dir=ctx.sandbox.scratch_dir,
        )
        shutil.move(str(generated), str(out_path))

    await ctx.emit_progress("converting", "Checking PDF pages...", 82)
    pages = _inspect_generated_pdf(out_path)
    duration_ms = int((time.monotonic() - started) * 1000)

    metadata = {
        "pages": pages,
        "engine": engine_used,
        **preflight_stats,
    }

    logger.info(
        "word_to_pdf_completed",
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
