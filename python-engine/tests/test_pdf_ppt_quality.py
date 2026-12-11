"""Enterprise quality, visual SSIM, security, and concurrency tests for pdf-to-ppt & ppt-to-pdf."""

from __future__ import annotations

import asyncio
import io
import shutil
import zipfile
from pathlib import Path

import docx
import img2pdf
import pikepdf
import pptx
import pytest
from PIL import Image, ImageDraw, ImageFont
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Inches, Pt

from convera_engine.converters.pdf_pptx.qa import verify_pptx_visual_quality
from convera_engine.converters.pdf_to_ppt import convert_pdf_to_ppt
from convera_engine.converters.ppt_to_pdf import convert_ppt_to_pdf
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, InputAssetSpec
from convera_engine.core.sandbox import JobSandbox
from convera_engine.libreoffice.warm_pool import get_warm_libreoffice_pool
from convera_engine.security.validators import validate_output_file

HAS_LIBREOFFICE = shutil.which("libreoffice") is not None or shutil.which("soffice") is not None


async def _noop_progress(_stage: str, _msg: str | None = None) -> None:
    return None


async def _noop_cancel() -> None:
    return None


def _ctx(
    sb: JobSandbox,
    tool_id: str,
    inputs: list[InputAssetSpec],
    *,
    options: dict[str, object] | None = None,
) -> ConverterContext:
    return ConverterContext(
        job_id=f"{sb.job_id}_{tool_id}",
        device_id="dev-qa",
        tool_id=tool_id,
        sandbox=sb,
        inputs=inputs,
        options=options or {},
        secrets={},
        emit_stage=_noop_progress,
        check_cancelled=_noop_cancel,
    )


def _create_rich_pptx(dest: Path, slides: int = 1, *, portrait: bool = False) -> Path:
    prs = pptx.Presentation()
    prs.slide_width = Inches(7.5 if portrait else 13.333)
    prs.slide_height = Inches(10.0 if portrait else 7.5)
    blank = prs.slide_layouts[6]

    im = Image.new("RGB", (260, 160), (241, 245, 249))
    draw = ImageDraw.Draw(im)
    draw.rectangle([20, 30, 120, 130], fill=(37, 99, 235))
    draw.ellipse([140, 30, 240, 130], fill=(16, 185, 129))
    buf = io.BytesIO()
    im.save(buf, format="PNG")

    for i in range(slides):
        slide = prs.slides.add_slide(blank)
        banner = slide.shapes.add_shape(
            MSO_SHAPE.RECTANGLE,
            Inches(0.5),
            Inches(0.4),
            Inches(6.4 if portrait else 12.2),
            Inches(0.8),
        )
        banner.fill.solid()
        banner.fill.fore_color.rgb = RGBColor(15, 23, 42)
        banner.text_frame.text = f"Convera QA Slide {i + 1} - \u03b1 \u03b2 \u2265 95%"
        banner.text_frame.paragraphs[0].font.size = Pt(20)
        banner.text_frame.paragraphs[0].font.bold = True
        banner.text_frame.paragraphs[0].font.color.rgb = RGBColor(255, 255, 255)

        left_box = slide.shapes.add_textbox(Inches(0.5), Inches(1.4), Inches(5.4), Inches(0.8))
        p_l = left_box.text_frame.paragraphs[0]
        p_l.text = "Left Column Metric: Warm UNO"
        p_l.font.size = Pt(13)

        right_box = slide.shapes.add_textbox(
            Inches(0.5 if portrait else 6.8),
            Inches(2.3 if portrait else 1.4),
            Inches(5.4),
            Inches(0.8),
        )
        p_r = right_box.text_frame.paragraphs[0]
        p_r.text = "Right Column Target: <1.0s €100"
        p_r.font.size = Pt(13)

        tbl_shape = slide.shapes.add_table(3, 3, Inches(0.5), Inches(2.5), Inches(5.8), Inches(1.5))
        tbl = tbl_shape.table
        for c_i, h in enumerate(["Tool", "Mode", "Status"]):
            tbl.cell(0, c_i).text = h
        tbl.cell(1, 0).text = "PDF to PPT"
        tbl.cell(1, 1).text = "Editable"
        tbl.cell(1, 2).text = "Verified"
        tbl.cell(2, 0).text = "PPT to PDF"
        tbl.cell(2, 1).text = "Warm UNO"
        tbl.cell(2, 2).text = "Verified"

        if i == 0:
            cdata = CategoryChartData()
            cdata.categories = ["Baseline", "Upgraded"]
            cdata.add_series("Quality", (0.68, 0.92))
            slide.shapes.add_chart(
                XL_CHART_TYPE.COLUMN_CLUSTERED,
                Inches(6.6 if not portrait else 0.5),
                Inches(2.5 if not portrait else 4.3),
                Inches(5.5),
                Inches(2.4),
                cdata,
            )

        buf.seek(0)
        slide.shapes.add_picture(
            buf,
            Inches(6.6 if not portrait else 0.5),
            Inches(5.1 if not portrait else 7.0),
            width=Inches(3.2),
        )
        slide.notes_slide.notes_text_frame.text = f"Detailed notes on slide {i + 1}"

    prs.save(dest)
    return dest


def _create_scanned_pdf(dest: Path) -> Path:
    img = Image.new("RGB", (1300, 500), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    font_path = "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"
    font = (
        ImageFont.truetype(font_path, 42)
        if Path(font_path).is_file()
        else ImageFont.load_default()
    )
    draw.rectangle([40, 40, 1260, 140], fill=(30, 41, 59))
    draw.text((70, 68), "CONVERA SCANNED DECK 2026", fill=(255, 255, 255), font=font)
    draw.text((70, 210), "Editable OCR Text Reconstruction", fill=(15, 23, 42), font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    dest.write_bytes(img2pdf.convert(buf.getvalue()))
    return dest


@pytest.mark.skipif(not HAS_LIBREOFFICE, reason="LibreOffice required for office QA tests")
async def test_pdf_to_ppt_rich_editable_tables_images_and_ssim(tmp_path: Path) -> None:
    try:
        with JobSandbox(tmp_path, "job_qa_pdfppt1") as sb:
            src_pptx = _create_rich_pptx(sb.safe_input_path("rich.pptx"), slides=2)
            ppt_pdf = await convert_ppt_to_pdf(
                _ctx(
                    sb,
                    "ppt-to-pdf",
                    [InputAssetSpec("p1", "rich.pptx", ".pptx", "u", local_path=src_pptx)],
                )
            )
            assert ppt_pdf.metadata["pages"] == 2
            assert ppt_pdf.metadata["pageParity"] is True
            assert ppt_pdf.metadata["dimensionParity"] is True

            res = await convert_pdf_to_ppt(
                _ctx(
                    sb,
                    "pdf-to-ppt",
                    [InputAssetSpec("p2", "rich.pdf", ".pdf", "u", local_path=ppt_pdf.output_path)],
                    options={"mode": "editable"},
                )
            )
            validate_output_file(res.output_path, ".pptx")
            assert res.metadata["slideCount"] == 2
            assert res.metadata["pageParity"] is True
            assert int(res.metadata["tables"]) >= 2
            assert int(res.metadata["images"]) >= 2
            assert float(res.metadata["textAccuracy"]) >= 0.85

            mean_ssim, min_ssim, _ = await verify_pptx_visual_quality(
                orig_pdf=ppt_pdf.output_path,
                out_pptx=res.output_path,
                scratch_dir=sb.scratch_dir,
            )
            assert mean_ssim >= 0.78
            assert min_ssim >= 0.75
    finally:
        await get_warm_libreoffice_pool().shutdown()


@pytest.mark.skipif(not HAS_LIBREOFFICE, reason="LibreOffice required for office QA tests")
async def test_pdf_to_ppt_preserves_columns_and_docx_tables(tmp_path: Path) -> None:
    try:
        with JobSandbox(tmp_path, "job_qa_docppt") as sb:
            d = docx.Document()
            d.add_heading("Convera Architecture Specification", level=1)
            d.add_paragraph("Preserves tables and Unicode: \u03b1 \u03b2 \u2265 €")
            tbl = d.add_table(rows=3, cols=2)
            tbl.cell(0, 0).text = "Module"
            tbl.cell(0, 1).text = "Status"
            tbl.cell(1, 0).text = "pdf-to-ppt"
            tbl.cell(1, 1).text = "Ready"
            tbl.cell(2, 0).text = "ppt-to-pdf"
            tbl.cell(2, 1).text = "Ready"
            docx_path = sb.safe_input_path("spec.docx")
            d.save(docx_path)

            from convera_engine.converters.word_to_pdf import convert_word_to_pdf

            pdf_res = await convert_word_to_pdf(
                _ctx(
                    sb,
                    "word-to-pdf",
                    [InputAssetSpec("d1", "spec.docx", ".docx", "u", local_path=docx_path)],
                )
            )
            ppt_res = await convert_pdf_to_ppt(
                _ctx(
                    sb,
                    "pdf-to-ppt",
                    [InputAssetSpec("d2", "spec.pdf", ".pdf", "u", local_path=pdf_res.output_path)],
                    options={"mode": "editable"},
                )
            )
            validate_output_file(ppt_res.output_path, ".pptx")
            assert ppt_res.metadata["tables"] >= 1
            assert float(ppt_res.metadata["textAccuracy"]) >= 0.90
    finally:
        await get_warm_libreoffice_pool().shutdown()


async def test_pdf_to_ppt_scanned_ocr_editable_and_images_mode(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_qa_scanppt") as sb:
        scanned = _create_scanned_pdf(sb.safe_input_path("scan.pdf"))
        res_edit = await convert_pdf_to_ppt(
            _ctx(
                sb,
                "pdf-to-ppt",
                [InputAssetSpec("s1", "scan.pdf", ".pdf", "u", local_path=scanned)],
                options={"mode": "editable"},
            )
        )
        validate_output_file(res_edit.output_path, ".pptx")
        assert int(res_edit.metadata["ocrPagesUsed"]) == 1
        assert int(res_edit.metadata["textBoxes"]) >= 1

        prs = pptx.Presentation(str(res_edit.output_path))
        slide_txt = " ".join(
            sh.text_frame.text for sh in prs.slides[0].shapes if sh.has_text_frame
        ).upper()
        assert "CONVERA" in slide_txt or "2026" in slide_txt

        res_img = await convert_pdf_to_ppt(
            _ctx(
                sb,
                "pdf-to-ppt",
                [InputAssetSpec("s2", "scan.pdf", ".pdf", "u", local_path=scanned)],
                options={"mode": "images"},
            )
        )
        validate_output_file(res_img.output_path, ".pptx")
        assert res_img.metadata["visualFallbackPages"] == [1]


@pytest.mark.skipif(not HAS_LIBREOFFICE, reason="LibreOffice required for office QA tests")
async def test_ppt_to_pdf_portrait_notes_and_concurrency(tmp_path: Path) -> None:
    try:
        with JobSandbox(tmp_path, "job_qa_pptpdf") as sb:
            port_pptx = _create_rich_pptx(
                sb.safe_input_path("portrait.pptx"), slides=2, portrait=True
            )
            res_port = await convert_ppt_to_pdf(
                _ctx(
                    sb,
                    "ppt-to-pdf",
                    [InputAssetSpec("p1", "portrait.pptx", ".pptx", "u", local_path=port_pptx)],
                    options={"includeNotes": False},
                )
            )
            assert res_port.metadata["pages"] == 2
            assert res_port.metadata["dimensionParity"] is True
            assert res_port.metadata["isPortrait"] is True
            assert res_port.metadata["blankPagesDetected"] == []

            res_notes = await convert_ppt_to_pdf(
                _ctx(
                    sb,
                    "ppt-to-pdf",
                    [InputAssetSpec("p2", "portrait.pptx", ".pptx", "u", local_path=port_pptx)],
                    options={"includeNotes": True},
                )
            )
            assert int(res_notes.metadata["pages"]) >= 2

        async def _worker(idx: int) -> Path:
            with JobSandbox(tmp_path, f"job_conc_{idx}") as c_sb:
                in_p = _create_rich_pptx(c_sb.safe_input_path(f"deck_{idx}.pptx"), slides=1)
                r = await convert_ppt_to_pdf(
                    _ctx(
                        c_sb,
                        "ppt-to-pdf",
                        [InputAssetSpec("c", in_p.name, ".pptx", "u", local_path=in_p)],
                    )
                )
                assert r.metadata["pages"] == 1
                return r.output_path

        outs = await asyncio.gather(*[_worker(i) for i in range(4)])
        assert len(outs) == 4
    finally:
        await get_warm_libreoffice_pool().shutdown()


async def test_security_guards_for_pdf_to_ppt_and_ppt_to_pdf(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_qa_sec") as sb:
        # 1. Encrypted PDF blocked
        plain_pdf = sb.safe_input_path("plain.pdf")
        enc_pdf = sb.safe_input_path("enc.pdf")
        with pikepdf.Pdf.new() as pdf:
            pdf.add_blank_page(page_size=(612, 792))
            pdf.save(plain_pdf)
            pdf.save(
                enc_pdf,
                encryption=pikepdf.Encryption(user="secret", owner="owner", R=4),
            )
        with pytest.raises(PermanentJobError):
            await convert_pdf_to_ppt(
                _ctx(
                    sb,
                    "pdf-to-ppt",
                    [InputAssetSpec("e1", "enc.pdf", ".pdf", "u", local_path=enc_pdf)],
                )
            )

        # 2. Invalid mode rejected
        with pytest.raises(PermanentJobError) as mode_exc:
            await convert_pdf_to_ppt(
                _ctx(
                    sb,
                    "pdf-to-ppt",
                    [InputAssetSpec("m1", "plain.pdf", ".pdf", "u", local_path=plain_pdf)],
                    options={"mode": "invalid"},
                )
            )
        assert mode_exc.value.code == "INVALID_JOB_OPTIONS"

        # 3. Macro-enabled PPTX blocked before LibreOffice invocation
        clean_pptx = _create_rich_pptx(sb.safe_input_path("clean.pptx"), slides=1)
        macro_pptx = sb.safe_input_path("macro.pptx")
        with zipfile.ZipFile(clean_pptx, "r") as zin, zipfile.ZipFile(macro_pptx, "w") as zout:
            for item in zin.infolist():
                zout.writestr(item, zin.read(item.filename))
            zout.writestr("ppt/vbaProject.bin", b"\x00\x01VBA_MACRO")
        with pytest.raises(PermanentJobError) as mac_exc:
            await convert_ppt_to_pdf(
                _ctx(
                    sb,
                    "ppt-to-pdf",
                    [InputAssetSpec("mac", "macro.pptx", ".pptx", "u", local_path=macro_pptx)],
                )
            )
        assert mac_exc.value.code == "UNSUPPORTED_FORMAT"
