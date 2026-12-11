"""Comprehensive fixture and OCR tests for all 7 Wave 2 conversion tools."""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import docx
import img2pdf
import openpyxl
import pikepdf
import pytest
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation

from convera_engine.converters.excel_to_pdf import convert_excel_to_pdf
from convera_engine.converters.pdf_to_excel import convert_pdf_to_excel
from convera_engine.converters.pdf_to_ppt import convert_pdf_to_ppt
from convera_engine.converters.pdf_to_word import convert_pdf_to_word
from convera_engine.converters.ppt_to_pdf import convert_ppt_to_pdf
from convera_engine.converters.ppt_to_word import convert_ppt_to_word
from convera_engine.converters.word_to_pdf import convert_word_to_pdf
from convera_engine.converters.word_to_ppt import convert_word_to_ppt
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, InputAssetSpec
from convera_engine.core.sandbox import JobSandbox
from convera_engine.main import build_default_registry
from convera_engine.security.validators import validate_output_file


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
) -> ConverterContext:
    return ConverterContext(
        job_id=sandbox.job_id,
        device_id="dev-wave2",
        tool_id=tool_id,
        sandbox=sandbox,
        inputs=inputs,
        options=options or {},
        secrets={},
        emit_stage=_noop_stage,
        check_cancelled=_noop_cancel,
    )


def _create_structured_docx(path: Path) -> Path:
    doc = docx.Document()
    doc.add_heading("Quarterly Review", level=1)
    doc.add_paragraph("Revenue increased 18 percent year over year.")
    doc.add_heading("Key Metrics", level=2)
    doc.add_paragraph("Active devices grew steadily.")
    tbl = doc.add_table(rows=3, cols=2)
    tbl.style = "Table Grid"
    data = [("Metric", "Value"), ("Uploads", "1240"), ("Jobs", "1190")]
    for r, (k, v) in enumerate(data):
        tbl.cell(r, 0).text = k
        tbl.cell(r, 1).text = v
    doc.save(str(path))
    return path


def _create_sample_pptx(path: Path) -> Path:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Convera Deck"
    slide.placeholders[1].text = "Automated conversion pipeline"
    slide.notes_slide.notes_text_frame.text = "Remember to highlight AES-256 security."
    prs.save(str(path))
    return path


def _create_sample_xlsx(path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget"
    rows = [
        ["Item", "Department", "Qty", "Amount"],
        ["Server", "Infra", 2, 1200],
        ["Storage", "Cloud", 5, 450],
        ["Audit", "Security", 1, 800],
    ]
    for row in rows:
        ws.append(row)
    wb.save(str(path))
    return path


def test_default_registry_contains_all_14_initial_tools() -> None:
    registry = build_default_registry()
    tools = registry.list_registered_tools()
    assert len(tools) == 14
    assert set(tools) == {
        "pdf-to-word",
        "word-to-pdf",
        "pdf-to-ppt",
        "ppt-to-pdf",
        "word-to-ppt",
        "ppt-to-word",
        "image-to-pdf",
        "pdf-to-image",
        "excel-to-pdf",
        "pdf-to-excel",
        "split-pdf",
        "merge-pdf",
        "compress-pdf",
        "protect-pdf",
    }


async def test_word_to_ppt_and_ppt_to_word_roundtrip(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_office_rt1") as sb:
        docx_path = _create_structured_docx(sb.safe_input_path("brief.docx"))
        res_ppt = await convert_word_to_ppt(
            _ctx(
                sb,
                "word-to-ppt",
                [InputAssetSpec("f1", "brief.docx", ".docx", "u", local_path=docx_path)],
                options={"splitBy": "headings", "theme": "dark"},
            )
        )
        validate_output_file(res_ppt.output_path, ".pptx")
        prs = Presentation(str(res_ppt.output_path))
        assert len(prs.slides) >= 2

        pptx_with_notes = _create_sample_pptx(sb.safe_input_path("deck.pptx"))
        res_doc = await convert_ppt_to_word(
            _ctx(
                sb,
                "ppt-to-word",
                [InputAssetSpec("f2", "deck.pptx", ".pptx", "u", local_path=pptx_with_notes)],
                options={"includeNotes": True, "includeThumbnails": False},
            )
        )
        validate_output_file(res_doc.output_path, ".docx")
        extracted = docx.Document(str(res_doc.output_path))
        full_text = "\n".join(p.text for p in extracted.paragraphs)
        assert "Convera Deck" in full_text
        assert "AES-256 security" in full_text


@pytest.mark.skipif(
    shutil.which("libreoffice") is None and shutil.which("soffice") is None,
    reason="LibreOffice binary required (runs inside python-engine Docker container)",
)
async def test_ppt_to_pdf_and_excel_to_pdf_and_pdf_extractions(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_wave2_lo1") as sb:
        # 1. PowerPoint to PDF
        pptx_path = _create_sample_pptx(sb.safe_input_path("deck.pptx"))
        res_ppt_pdf = await convert_ppt_to_pdf(
            _ctx(
                sb,
                "ppt-to-pdf",
                [InputAssetSpec("f1", "deck.pptx", ".pptx", "u", local_path=pptx_path)],
            )
        )
        validate_output_file(res_ppt_pdf.output_path, ".pdf")
        with pikepdf.open(res_ppt_pdf.output_path) as pdf:
            assert len(pdf.pages) >= 1

        # 2. Excel (.xlsx + .csv) to PDF
        xlsx_path = _create_sample_xlsx(sb.safe_input_path("budget.xlsx"))
        res_xlsx_pdf = await convert_excel_to_pdf(
            _ctx(
                sb,
                "excel-to-pdf",
                [InputAssetSpec("f2", "budget.xlsx", ".xlsx", "u", local_path=xlsx_path)],
                options={"orientation": "landscape", "fitToPage": True},
            )
        )
        validate_output_file(res_xlsx_pdf.output_path, ".pdf")

        csv_path = sb.safe_input_path("data.csv")
        csv_path.write_text("Name,Score\nAlice,95\nBob,88\n", encoding="utf-8")
        res_csv_pdf = await convert_excel_to_pdf(
            _ctx(
                sb,
                "excel-to-pdf",
                [InputAssetSpec("f3", "data.csv", ".csv", "u", local_path=csv_path)],
            )
        )
        validate_output_file(res_csv_pdf.output_path, ".pdf")

        # 3. PDF to PowerPoint (both editable and images modes)
        res_pdf_ppt_edit = await convert_pdf_to_ppt(
            _ctx(
                sb,
                "pdf-to-ppt",
                [InputAssetSpec("f4", "deck.pdf", ".pdf", "u", local_path=res_ppt_pdf.output_path)],
                options={"mode": "editable"},
            )
        )
        validate_output_file(res_pdf_ppt_edit.output_path, ".pptx")

        res_pdf_ppt_img = await convert_pdf_to_ppt(
            _ctx(
                sb,
                "pdf-to-ppt",
                [InputAssetSpec("f5", "deck.pdf", ".pdf", "u", local_path=res_ppt_pdf.output_path)],
                options={"mode": "images"},
            )
        )
        validate_output_file(res_pdf_ppt_img.output_path, ".pptx")

        # 4. Digital DOCX -> PDF -> PDF to Word
        docx_path = _create_structured_docx(sb.safe_input_path("report.docx"))
        word_pdf_res = await convert_word_to_pdf(
            _ctx(
                sb,
                "word-to-pdf",
                [InputAssetSpec("f6", "report.docx", ".docx", "u", local_path=docx_path)],
            )
        )
        res_pdf_word = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [
                    InputAssetSpec(
                        "f7", "report.pdf", ".pdf", "u", local_path=word_pdf_res.output_path
                    )
                ],
                options={"ocrMode": "off"},
            )
        )
        validate_output_file(res_pdf_word.output_path, ".docx")
        out_doc = docx.Document(str(res_pdf_word.output_path))
        joined = "\n".join(p.text for p in out_doc.paragraphs)
        assert "Quarterly Review" in joined

        # 5. Table PDF -> PDF to Excel
        res_pdf_excel = await convert_pdf_to_excel(
            _ctx(
                sb,
                "pdf-to-excel",
                [
                    InputAssetSpec(
                        "f8", "budget.pdf", ".pdf", "u", local_path=res_xlsx_pdf.output_path
                    )
                ],
                options={"structure": "per_table"},
            )
        )
        validate_output_file(res_pdf_excel.output_path, ".xlsx")
        out_wb = openpyxl.load_workbook(str(res_pdf_excel.output_path))
        assert len(out_wb.sheetnames) >= 1
        first_ws = out_wb[out_wb.sheetnames[0]]
        sheet_vals = [
            str(c.value) for row in first_ws.iter_rows() for c in row if c.value is not None
        ]
        assert any("Server" in v or "Budget" in v or "Infra" in v for v in sheet_vals)

        # 6. Non-table blank PDF -> NO_TABLES_DETECTED
        blank_pdf = sb.safe_input_path("blank.pdf")
        with pikepdf.Pdf.new() as blank:
            blank.add_blank_page(page_size=(595, 842))
            blank.save(blank_pdf)
        with pytest.raises(PermanentJobError) as exc_info:
            await convert_pdf_to_excel(
                _ctx(
                    sb,
                    "pdf-to-excel",
                    [InputAssetSpec("f9", "blank.pdf", ".pdf", "u", local_path=blank_pdf)],
                )
            )
        assert exc_info.value.code == "NO_TABLES_DETECTED"


async def test_pdf_to_word_scanned_ocr_pipeline(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_ocr_01") as sb:
        img = Image.new("RGB", (1200, 400), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        font_path = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
        font = (
            ImageFont.truetype(font_path, 42)
            if Path(font_path).is_file()
            else ImageFont.load_default()
        )
        draw.text((80, 150), "CONVERA SCANNED DOCUMENT 2026", fill=(0, 0, 0), font=font)

        png_buf = io.BytesIO()
        img.save(png_buf, format="PNG")
        scanned_pdf = sb.safe_input_path("scanned.pdf")
        scanned_pdf.write_bytes(img2pdf.convert(png_buf.getvalue()))

        res = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [InputAssetSpec("f1", "scanned.pdf", ".pdf", "u", local_path=scanned_pdf)],
                options={"ocrMode": "auto"},
            )
        )
        validate_output_file(res.output_path, ".docx")
        assert res.metadata["ocrPagesUsed"] == 1
        out_doc = docx.Document(str(res.output_path))
        extracted = " ".join(p.text for p in out_doc.paragraphs).upper()
        assert "CONVERA" in extracted or "2026" in extracted
