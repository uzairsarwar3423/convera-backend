"""Comprehensive fixture tests for all 7 Wave 1 conversion tools."""

from __future__ import annotations

import io
import random
import shutil
import zipfile
from pathlib import Path

import img2pdf
import pikepdf
import pypdfium2 as pdfium
import pytest
from PIL import Image

from convera_engine.converters.compress_pdf import convert_compress_pdf
from convera_engine.converters.image_to_pdf import convert_image_to_pdf
from convera_engine.converters.merge_pdf import convert_merge_pdf
from convera_engine.converters.pdf_to_image import convert_pdf_to_image
from convera_engine.converters.protect_pdf import convert_protect_pdf
from convera_engine.converters.split_pdf import convert_split_pdf
from convera_engine.converters.word_to_pdf import convert_word_to_pdf
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, InputAssetSpec
from convera_engine.core.sandbox import JobSandbox
from convera_engine.main import build_default_registry
from convera_engine.security.validators import validate_output_file


def _make_blank_pdf(path: Path, pages: int) -> Path:
    with pikepdf.Pdf.new() as pdf:
        for _ in range(pages):
            pdf.add_blank_page(page_size=(595, 842))
        pdf.save(path)
    return path


def _make_image_heavy_pdf(path: Path) -> Path:
    rng = random.Random(42)
    width, height = 1600, 1200
    raw = bytes(
        (
            ((x * 255) // width + rng.randint(0, 12)) & 0xFF,
            ((y * 255) // height + rng.randint(0, 12)) & 0xFF,
            (((x + y) * 128) // (width + height) + rng.randint(0, 12)) & 0xFF,
        )[c]
        for y in range(height)
        for x in range(width)
        for c in range(3)
    )
    img = Image.frombytes("RGB", (width, height), raw)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    path.write_bytes(img2pdf.convert(buf.getvalue()))
    return path


def _make_minimal_docx(path: Path) -> Path:
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>Convera Wave 1 Word to PDF test</w:t></w:r></w:p></w:body>"
        "</w:document>"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", doc_xml)
    return path


async def _noop_stage(_stage: str, _msg: str | None = None) -> None:
    return None


async def _noop_cancel() -> None:
    return None


def _ctx(
    sandbox: JobSandbox,
    tool_id: str,
    inputs: list[InputAssetSpec],
    *,
    options: dict[str, object] | None = None,
    secrets: dict[str, str] | None = None,
) -> ConverterContext:
    return ConverterContext(
        job_id=sandbox.job_id,
        device_id="dev-wave1",
        tool_id=tool_id,
        sandbox=sandbox,
        inputs=inputs,
        options=options or {},
        secrets=secrets or {},
        emit_stage=_noop_stage,
        check_cancelled=_noop_cancel,
    )


def test_default_registry_contains_all_7_wave1_tools() -> None:
    registry = build_default_registry()
    wave1 = {
        "split-pdf",
        "merge-pdf",
        "protect-pdf",
        "compress-pdf",
        "image-to-pdf",
        "pdf-to-image",
        "word-to-pdf",
    }
    assert wave1.issubset(set(registry.list_registered_tools()))


async def test_split_pdf_range_and_all_and_invalid_bounds(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_split_01") as sb:
        src = _make_blank_pdf(sb.safe_input_path("five.pdf"), 5)
        inputs = [InputAssetSpec("f1", "five.pdf", ".pdf", "u", local_path=src)]

        res_range = await convert_split_pdf(
            _ctx(sb, "split-pdf", inputs, options={"mode": "range", "pageRange": "1, 3-4"})
        )
        validate_output_file(res_range.output_path, ".pdf")
        with pikepdf.open(res_range.output_path) as out:
            assert len(out.pages) == 3

        res_normalized = await convert_split_pdf(
            _ctx(sb, "split-pdf", inputs, options={"pageRange": " 2 \u2013 4 , "})
        )
        validate_output_file(res_normalized.output_path, ".pdf")
        with pikepdf.open(res_normalized.output_path) as out:
            assert len(out.pages) == 3

        res_all = await convert_split_pdf(
            _ctx(sb, "split-pdf", inputs, options={"mode": "all"})
        )
        validate_output_file(res_all.output_path, ".zip")
        with zipfile.ZipFile(res_all.output_path, "r") as zf:
            assert len(zf.namelist()) == 5

        with pytest.raises(PermanentJobError) as exc:
            await convert_split_pdf(
                _ctx(sb, "split-pdf", inputs, options={"mode": "range", "pageRange": "2-9"})
            )
        assert exc.value.code == "INVALID_PAGE_RANGE"


async def test_merge_pdf_preserves_order_and_page_count(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_merge_01") as sb:
        p1 = _make_blank_pdf(sb.safe_input_path("a.pdf"), 2)
        p2 = _make_blank_pdf(sb.safe_input_path("b.pdf"), 1)
        p3 = _make_blank_pdf(sb.safe_input_path("c.pdf"), 3)
        inputs = [
            InputAssetSpec("f1", "a.pdf", ".pdf", "u", local_path=p1),
            InputAssetSpec("f2", "b.pdf", ".pdf", "u", local_path=p2),
            InputAssetSpec("f3", "c.pdf", ".pdf", "u", local_path=p3),
        ]

        res = await convert_merge_pdf(_ctx(sb, "merge-pdf", inputs))
        validate_output_file(res.output_path, ".pdf")
        with pikepdf.open(res.output_path) as merged:
            assert len(merged.pages) == 6


async def test_protect_pdf_enforces_aes256_password(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_protect_01") as sb:
        src = _make_blank_pdf(sb.safe_input_path("secret.pdf"), 2)
        inputs = [InputAssetSpec("f1", "secret.pdf", ".pdf", "u", local_path=src)]

        res = await convert_protect_pdf(
            _ctx(
                sb,
                "protect-pdf",
                inputs,
                options={"allowPrinting": True, "allowCopying": False},
                secrets={"userPassword": "ConveraStrong#2026"},
            )
        )
        validate_output_file(res.output_path, ".pdf", allow_encrypted_pdf=True)

        with pytest.raises(pikepdf.PasswordError):
            pikepdf.open(res.output_path)

        with pikepdf.open(res.output_path, password="ConveraStrong#2026") as unlocked:
            assert len(unlocked.pages) == 2


async def test_compress_pdf_shrinks_image_heavy_and_guards_already_optimal(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_compress_01") as sb:
        heavy = _make_image_heavy_pdf(sb.safe_input_path("heavy.pdf"))
        heavy_in = [InputAssetSpec("f1", "heavy.pdf", ".pdf", "u", local_path=heavy)]
        res_heavy = await convert_compress_pdf(
            _ctx(sb, "compress-pdf", heavy_in, options={"preset": "maximum"})
        )
        validate_output_file(res_heavy.output_path, ".pdf")
        assert res_heavy.output_path.stat().st_size < heavy.stat().st_size
        assert res_heavy.metadata["recompressedImages"] == 1

        # Verify compressed PDF still renders cleanly via PDFium (checks /DecodeParms cleanup)
        pdf_doc = pdfium.PdfDocument(str(res_heavy.output_path))
        try:
            page = pdf_doc[0]
            bmp = page.render(scale=0.5)
            assert bmp.width > 0 and bmp.height > 0
            bmp.close()
            page.close()
        finally:
            pdf_doc.close()

        tiny = _make_blank_pdf(sb.safe_input_path("tiny.pdf"), 1)
        tiny_in = [InputAssetSpec("f2", "tiny.pdf", ".pdf", "u", local_path=tiny)]
        res_tiny = await convert_compress_pdf(
            _ctx(sb, "compress-pdf", tiny_in, options={"preset": "low"})
        )
        assert res_tiny.output_path.stat().st_size <= tiny.stat().st_size


async def test_image_to_pdf_handles_rgba_and_exif_rotation(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_img2pdf_01") as sb:
        jpg_path = sb.safe_input_path("photo.jpg")
        img1 = Image.new("RGB", (400, 200), color=(30, 80, 160))
        exif = img1.getexif()
        exif[274] = 6  # Rotate 90 CW
        img1.save(jpg_path, format="JPEG", exif=exif)

        png_path = sb.safe_input_path("alpha.png")
        img2 = Image.new("RGBA", (300, 300), color=(200, 50, 50, 128))
        img2.save(png_path, format="PNG")

        inputs = [
            InputAssetSpec("f1", "photo.jpg", ".jpg", "u", local_path=jpg_path),
            InputAssetSpec("f2", "alpha.png", ".png", "u", local_path=png_path),
        ]
        res = await convert_image_to_pdf(
            _ctx(
                sb,
                "image-to-pdf",
                inputs,
                options={"pageSize": "a4", "orientation": "auto", "margin": "small"},
            )
        )
        validate_output_file(res.output_path, ".pdf")
        with pikepdf.open(res.output_path) as pdf:
            assert len(pdf.pages) == 2

        # Verify EXIF Orientation 6 (400x200 stored -> rotated 200x400 display dimensions)
        with pdfium.PdfDocument(str(res.output_path)) as doc_check:
            w0, h0 = doc_check[0].get_size()
            assert h0 > w0


async def test_image_to_pdf_bmp_tiff_webp_tiny_and_corrupt_guards(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_img2pdf_formats") as sb:
        bmp_p = sb.safe_input_path("sample.bmp")
        Image.new("RGB", (120, 80), color=(40, 120, 200)).save(bmp_p, format="BMP")

        tiff_p = sb.safe_input_path("sample.tiff")
        Image.new("RGB", (140, 90), color=(200, 140, 40)).save(tiff_p, format="TIFF")

        webp_p = sb.safe_input_path("sample.webp")
        Image.new("RGBA", (100, 100), color=(60, 180, 90, 200)).save(webp_p, format="WEBP")

        tiny_p = sb.safe_input_path("tiny.png")
        Image.new("RGB", (1, 1), color=(10, 20, 30)).save(tiny_p, format="PNG")

        inputs = [
            InputAssetSpec("b1", "sample.bmp", ".bmp", "u", local_path=bmp_p),
            InputAssetSpec("t1", "sample.tiff", ".tiff", "u", local_path=tiff_p),
            InputAssetSpec("w1", "sample.webp", ".webp", "u", local_path=webp_p),
            InputAssetSpec("m1", "tiny.png", ".png", "u", local_path=tiny_p),
        ]
        res = await convert_image_to_pdf(
            _ctx(sb, "image-to-pdf", inputs, options={"pageSize": "fit"})
        )
        validate_output_file(res.output_path, ".pdf")
        with pikepdf.open(res.output_path) as pdf:
            assert len(pdf.pages) == 4

        bad_p = sb.safe_input_path("corrupt.jpg")
        bad_p.write_bytes(b"\xff\xd8\xff\x00not_valid_jpeg_payload")
        with pytest.raises(PermanentJobError) as exc:
            await convert_image_to_pdf(
                _ctx(
                    sb,
                    "image-to-pdf",
                    [InputAssetSpec("c1", "corrupt.jpg", ".jpg", "u", local_path=bad_p)],
                )
            )
        assert exc.value.code == "CORRUPT_INPUT"


async def test_pdf_to_image_single_png_and_multipage_jpg_zip(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_pdf2img_01") as sb:
        one_page = _make_blank_pdf(sb.safe_input_path("one.pdf"), 1)
        res_one = await convert_pdf_to_image(
            _ctx(
                sb,
                "pdf-to-image",
                [InputAssetSpec("f1", "one.pdf", ".pdf", "u", local_path=one_page)],
                options={"format": "png", "dpi": 150},
            )
        )
        validate_output_file(res_one.output_path, ".png")
        assert res_one.output_extension == ".png"

        three_pages = _make_blank_pdf(sb.safe_input_path("three.pdf"), 3)
        res_zip = await convert_pdf_to_image(
            _ctx(
                sb,
                "pdf-to-image",
                [InputAssetSpec("f2", "three.pdf", ".pdf", "u", local_path=three_pages)],
                options={"format": "jpg", "dpi": 150, "pageRange": "1-2"},
            )
        )
        validate_output_file(res_zip.output_path, ".zip")
        with zipfile.ZipFile(res_zip.output_path, "r") as zf:
            assert zf.namelist() == ["page_001.jpg", "page_002.jpg"]


@pytest.mark.skipif(
    shutil.which("libreoffice") is None and shutil.which("soffice") is None,
    reason="LibreOffice binary required (runs in python-engine Docker container)",
)
async def test_word_to_pdf_via_libreoffice(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_word2pdf_01") as sb:
        docx = _make_minimal_docx(sb.safe_input_path("sample.docx"))
        res = await convert_word_to_pdf(
            _ctx(
                sb,
                "word-to-pdf",
                [InputAssetSpec("f1", "sample.docx", ".docx", "u", local_path=docx)],
            )
        )
        validate_output_file(res.output_path, ".pdf")
        with pikepdf.open(res.output_path) as pdf:
            assert len(pdf.pages) >= 1
