"""Input and output binary security validators for Convera Python Engine."""

from __future__ import annotations

import zipfile
from pathlib import Path

import docx
import pikepdf
import pypdfium2 as pdfium
from lxml import etree

from convera_engine.core.errors import PermanentJobError

PDF_MAGIC = b"%PDF-"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
JPEG_MAGIC = b"\xff\xd8\xff"
ZIP_MAGIC = b"PK\x03\x04"
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
RIFF_MAGIC = b"RIFF"
WEBP_MAGIC = b"WEBP"
BMP_MAGIC = b"BM"
TIFF_LE_MAGIC = b"II*\x00"
TIFF_BE_MAGIC = b"MM\x00*"
HEIC_BRANDS = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1"})

OOXML_DIR_MAP = {
    ".docx": "word/",
    ".pptx": "ppt/",
    ".xlsx": "xl/",
}


def validate_magic_bytes(path: Path, expected_ext: str) -> None:
    """Verify binary file header matches the expected file extension."""
    ext = expected_ext.lower()
    if not path.is_file():
        raise PermanentJobError("INVALID_FILE_FORMAT", "Input file does not exist.")

    size = path.stat().st_size
    if size <= 0:
        raise PermanentJobError("INVALID_FILE_FORMAT", "File is empty (0 bytes).")

    with path.open("rb") as handle:
        header = handle.read(64)

    if ext == ".pdf":
        if not header.startswith(PDF_MAGIC):
            raise PermanentJobError("INVALID_FILE_FORMAT", "Missing %PDF- signature.")
    elif ext == ".png":
        if not header.startswith(PNG_MAGIC):
            raise PermanentJobError("INVALID_FILE_FORMAT", "Invalid PNG signature.")
    elif ext in {".jpg", ".jpeg"}:
        if not header.startswith(JPEG_MAGIC):
            raise PermanentJobError("INVALID_FILE_FORMAT", "Invalid JPEG signature.")
    elif ext == ".webp":
        if len(header) < 12 or header[:4] != RIFF_MAGIC or header[8:12] != WEBP_MAGIC:
            raise PermanentJobError("INVALID_FILE_FORMAT", "Invalid WebP signature.")
    elif ext == ".bmp":
        if len(header) < 26 or not header.startswith(BMP_MAGIC):
            raise PermanentJobError("INVALID_FILE_FORMAT", "Invalid BMP signature.")
    elif ext in {".tif", ".tiff"}:
        if len(header) < 4 or not header.startswith((TIFF_LE_MAGIC, TIFF_BE_MAGIC)):
            raise PermanentJobError("INVALID_FILE_FORMAT", "Invalid TIFF signature.")
    elif ext in {".heic", ".heif"}:
        if len(header) < 12 or header[4:8] != b"ftyp" or header[8:12] not in HEIC_BRANDS:
            raise PermanentJobError("INVALID_FILE_FORMAT", "Invalid HEIC ISO BMFF signature.")
    elif ext in OOXML_DIR_MAP or ext == ".zip":
        if not header.startswith(ZIP_MAGIC):
            raise PermanentJobError(
                "INVALID_FILE_FORMAT", f"Invalid ZIP/OOXML signature for {ext}."
            )
    elif ext in {".doc", ".ppt", ".xls"}:
        if not header.startswith(OLE2_MAGIC):
            raise PermanentJobError("INVALID_FILE_FORMAT", f"Invalid OLE2 signature for {ext}.")
    elif ext == ".csv":
        if header.startswith((b"MZ", b"\x7fELF", PDF_MAGIC, ZIP_MAGIC)):
            raise PermanentJobError("INVALID_FILE_FORMAT", "Binary file disguised as CSV.")
        with path.open("rb") as handle:
            if b"\x00" in handle.read(8192):
                raise PermanentJobError("INVALID_FILE_FORMAT", "NUL bytes detected in CSV.")
    else:
        raise PermanentJobError("UNSUPPORTED_FORMAT", f"Unsupported extension {ext}.")


def validate_ooxml_zip_safety(
    path: Path,
    expected_ext: str,
    *,
    max_uncompressed_bytes: int = 250 * 1024 * 1024,
    max_ratio: float = 100.0,
) -> None:
    """Guard against ZIP bombs, path-traversal ZIP entries, and mismatched OOXML archives."""
    ext = expected_ext.lower()
    compressed_size = max(path.stat().st_size, 1)

    try:
        with zipfile.ZipFile(path, "r") as archive:
            total_uncompressed = 0
            names: list[str] = []
            for info in archive.infolist():
                if info.filename.startswith("/") or ".." in Path(info.filename).parts:
                    raise PermanentJobError(
                        "INVALID_FILE_FORMAT", "Archive contains unsafe path traversal entry."
                    )
                total_uncompressed += max(info.file_size, 0)
                if total_uncompressed > max_uncompressed_bytes:
                    raise PermanentJobError(
                        "FILE_TOO_LARGE",
                        "Archive uncompressed payload exceeds security limit.",
                    )
                names.append(info.filename)

            ratio = total_uncompressed / compressed_size
            if ratio > max_ratio:
                raise PermanentJobError(
                    "INVALID_FILE_FORMAT",
                    f"Suspicious archive compression ratio ({ratio:.1f}:1).",
                )

            required_dir = OOXML_DIR_MAP.get(ext)
            if required_dir and not any(name.startswith(required_dir) for name in names):
                raise PermanentJobError(
                    "INVALID_FILE_FORMAT",
                    f"OOXML archive missing expected {required_dir} directory.",
                )
            if ext == ".docx":
                if "word/document.xml" not in names:
                    raise PermanentJobError(
                        "INVALID_FILE_FORMAT",
                        "DOCX archive missing required word/document.xml.",
                    )
                try:
                    parser = etree.XMLParser(
                        resolve_entities=False,
                        no_network=True,
                        dtd_validation=False,
                        huge_tree=False,
                    )
                    etree.fromstring(archive.read("word/document.xml"), parser=parser)
                except etree.XMLSyntaxError as exc:
                    raise PermanentJobError(
                        "CORRUPT_INPUT", f"DOCX contains malformed XML: {exc}"
                    ) from exc
    except zipfile.BadZipFile as exc:
        raise PermanentJobError("CORRUPT_INPUT", f"Corrupt ZIP/OOXML file: {exc}") from exc


def validate_pdf_safety(
    path: Path,
    *,
    max_pages: int = 200,
    allow_encrypted: bool = False,
) -> int:
    """Validate PDF integrity, detect encryption, and enforce page-count bounds via pikepdf."""
    try:
        with pikepdf.open(path) as pdf:
            page_count = len(pdf.pages)
    except pikepdf.PasswordError as exc:
        if not allow_encrypted:
            raise PermanentJobError(
                "ENCRYPTED_INPUT_UNSUPPORTED",
                "This PDF is password-protected and cannot be processed.",
            ) from exc
        return 0
    except pikepdf.PdfError as exc:
        raise PermanentJobError("CORRUPT_INPUT", f"Corrupt or unreadable PDF: {exc}") from exc

    if page_count <= 0:
        raise PermanentJobError("CORRUPT_INPUT", "PDF contains zero pages.")
    if page_count > max_pages:
        raise PermanentJobError(
            "PAGE_LIMIT_EXCEEDED",
            f"PDF has {page_count} pages, exceeding the {max_pages}-page limit.",
        )
    return page_count


def validate_input_file(
    path: Path,
    expected_ext: str,
    *,
    max_pages: int = 200,
    max_ooxml_bytes: int = 250 * 1024 * 1024,
    max_zip_ratio: float = 100.0,
) -> int | None:
    """Run full input security validation; returns PDF page count when applicable."""
    ext = expected_ext.lower()
    validate_magic_bytes(path, ext)

    if ext in OOXML_DIR_MAP:
        validate_ooxml_zip_safety(
            path,
            ext,
            max_uncompressed_bytes=max_ooxml_bytes,
            max_ratio=max_zip_ratio,
        )
        return None
    if ext == ".pdf":
        return validate_pdf_safety(path, max_pages=max_pages)
    return None


def validate_output_file(
    path: Path, expected_ext: str, *, allow_encrypted_pdf: bool = False
) -> None:
    """Verify generated output is non-empty, has valid magic bytes, and opens cleanly."""
    ext = expected_ext.lower()
    validate_magic_bytes(path, ext)

    if ext == ".pdf":
        try:
            with pikepdf.open(path) as pdf:
                if len(pdf.pages) <= 0:
                    raise PermanentJobError("CONVERSION_FAILED", "Generated PDF has zero pages.")
            if not allow_encrypted_pdf:
                pdfium_doc = pdfium.PdfDocument(str(path))
                try:
                    if len(pdfium_doc) <= 0:
                        raise PermanentJobError(
                            "CONVERSION_FAILED", "Generated PDF has no renderable pages."
                        )
                finally:
                    pdfium_doc.close()
        except pikepdf.PasswordError as exc:
            if not allow_encrypted_pdf:
                raise PermanentJobError(
                    "CONVERSION_FAILED", "Generated PDF unexpectedly encrypted."
                ) from exc
        except (pikepdf.PdfError, pdfium.PdfiumError) as exc:
            raise PermanentJobError(
                "CONVERSION_FAILED", f"Generated PDF failed validation: {exc}"
            ) from exc
    elif ext in OOXML_DIR_MAP or ext == ".zip":
        try:
            with zipfile.ZipFile(path, "r") as archive:
                bad_entry = archive.testzip()
                if bad_entry is not None:
                    raise PermanentJobError(
                        "CONVERSION_FAILED",
                        f"Generated archive failed CRC check at {bad_entry}.",
                    )
            if ext == ".docx":
                parsed_doc = docx.Document(str(path))
                if parsed_doc.element.body is None:
                    raise PermanentJobError(
                        "CONVERSION_FAILED", "Generated DOCX document body is missing."
                    )
        except (zipfile.BadZipFile, Exception) as exc:
            if isinstance(exc, PermanentJobError):
                raise
            raise PermanentJobError(
                "CONVERSION_FAILED", f"Generated archive invalid: {exc}"
            ) from exc
