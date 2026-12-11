"""Benchmark all 14 Convera Python conversion pipelines for latency and peak RSS."""

from __future__ import annotations

import asyncio
import io
import json
import resource
import tempfile
import time
from pathlib import Path

import docx
import img2pdf
import openpyxl
import pikepdf
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation

from convera_engine.core.registry import ConverterContext, InputAssetSpec
from convera_engine.core.sandbox import JobSandbox
from convera_engine.main import build_default_registry


async def _noop_stage(_s: str, _m: str | None = None) -> None:
    return None


async def _noop_cancel() -> None:
    return None


def _build_fixtures(fix_dir: Path) -> dict[str, Path]:
    fix_dir.mkdir(parents=True, exist_ok=True)

    # 3-page PDF
    pdf_3p = fix_dir / "sample_3p.pdf"
    with pikepdf.Pdf.new() as pdf:
        for _ in range(3):
            pdf.add_blank_page(page_size=(595, 842))
        pdf.save(pdf_3p)

    # PNG image + image-heavy PDF
    img = Image.new("RGB", (1200, 900), color=(240, 240, 245))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(100, 100), (1100, 800)], outline=(15, 23, 42), width=6)
    img_png = fix_dir / "sample.png"
    img.save(img_png, format="PNG")
    img_pdf = fix_dir / "img_heavy.pdf"
    img_pdf.write_bytes(img2pdf.convert(img_png.read_bytes()))

    # DOCX with headings + table
    doc = docx.Document()
    doc.add_heading("Benchmark Title", level=1)
    doc.add_paragraph("Body paragraph for conversion benchmark.")
    tbl = doc.add_table(rows=3, cols=2)
    for r, row in enumerate([("Item", "Cost"), ("Compute", "40"), ("Redis", "20")]):
        tbl.cell(r, 0).text = row[0]
        tbl.cell(r, 1).text = row[1]
    sample_docx = fix_dir / "sample.docx"
    doc.save(str(sample_docx))

    # PPTX
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Benchmark Deck"
    slide.placeholders[1].text = "Slide bullet item"
    slide.notes_slide.notes_text_frame.text = "Speaker note"
    sample_pptx = fix_dir / "sample.pptx"
    prs.save(str(sample_pptx))

    # XLSX
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.print_options.gridLines = True
    for row in [["ColA", "ColB", "ColC"], ["Row1", 100, "OK"], ["Row2", 250, "OK"]]:
        ws.append(row)
    sample_xlsx = fix_dir / "sample.xlsx"
    wb.save(str(sample_xlsx))

    # Scanned OCR PDF
    ocr_img = Image.new("RGB", (1000, 300), color=(255, 255, 255))
    d2 = ImageDraw.Draw(ocr_img)
    font_path = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
    font = ImageFont.truetype(font_path, 36) if Path(font_path).is_file() else ImageFont.load_default()
    d2.text((50, 120), "CONVERA BENCHMARK 2026", fill=(0, 0, 0), font=font)
    buf = io.BytesIO()
    ocr_img.save(buf, format="PNG")
    ocr_pdf = fix_dir / "scanned.pdf"
    ocr_pdf.write_bytes(img2pdf.convert(buf.getvalue()))

    return {
        "pdf_3p": pdf_3p,
        "img_png": img_png,
        "img_pdf": img_pdf,
        "docx": sample_docx,
        "pptx": sample_pptx,
        "xlsx": sample_xlsx,
        "ocr_pdf": ocr_pdf,
    }


async def run_benchmarks() -> None:
    registry = build_default_registry()
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        fix = _build_fixtures(tmp_path / "fixtures")

        # Generate digital table PDF via word-to-pdf & excel-to-pdf first
        async def _prep_pdf(tool_id: str, src: Path, ext: str, name: str) -> Path:
            with JobSandbox(tmp_path, f"prep_{tool_id}") as sb:
                handler = registry.get(tool_id)
                res = await handler(
                    ConverterContext(
                        job_id=sb.job_id,
                        device_id="bench",
                        tool_id=tool_id,
                        sandbox=sb,
                        inputs=[InputAssetSpec("p", src.name, ext, "u", local_path=src)],
                        options={},
                        secrets={},
                        emit_stage=_noop_stage,
                        check_cancelled=_noop_cancel,
                    )
                )
                dest = tmp_path / "fixtures" / name
                dest.write_bytes(res.output_path.read_bytes())
                return dest

        digital_doc_pdf = await _prep_pdf("word-to-pdf", fix["docx"], ".docx", "digital_doc.pdf")
        table_pdf = await _prep_pdf("excel-to-pdf", fix["xlsx"], ".xlsx", "table.pdf")

        cases = [
            ("split-pdf", [InputAssetSpec("1", "s.pdf", ".pdf", "u", local_path=fix["pdf_3p"])], {"mode": "range", "pageRange": "1-2"}, {}),
            ("merge-pdf", [InputAssetSpec("1", "a.pdf", ".pdf", "u", local_path=fix["pdf_3p"]), InputAssetSpec("2", "b.pdf", ".pdf", "u", local_path=fix["pdf_3p"])], {}, {}),
            ("protect-pdf", [InputAssetSpec("1", "s.pdf", ".pdf", "u", local_path=fix["pdf_3p"])], {}, {"userPassword": "BenchPassword1"}),
            ("compress-pdf", [InputAssetSpec("1", "h.pdf", ".pdf", "u", local_path=fix["img_pdf"])], {"preset": "balanced"}, {}),
            ("image-to-pdf", [InputAssetSpec("1", "i.png", ".png", "u", local_path=fix["img_png"])], {"pageSize": "a4"}, {}),
            ("pdf-to-image", [InputAssetSpec("1", "s.pdf", ".pdf", "u", local_path=fix["pdf_3p"])], {"format": "png", "dpi": 150, "pageRange": "1"}, {}),
            ("word-to-pdf", [InputAssetSpec("1", "s.docx", ".docx", "u", local_path=fix["docx"])], {}, {}),
            ("ppt-to-pdf", [InputAssetSpec("1", "s.pptx", ".pptx", "u", local_path=fix["pptx"])], {}, {}),
            ("excel-to-pdf", [InputAssetSpec("1", "s.xlsx", ".xlsx", "u", local_path=fix["xlsx"])], {}, {}),
            ("word-to-ppt", [InputAssetSpec("1", "s.docx", ".docx", "u", local_path=fix["docx"])], {}, {}),
            ("ppt-to-word", [InputAssetSpec("1", "s.pptx", ".pptx", "u", local_path=fix["pptx"])], {}, {}),
            ("pdf-to-ppt", [InputAssetSpec("1", "d.pdf", ".pdf", "u", local_path=digital_doc_pdf)], {"mode": "editable"}, {}),
            ("pdf-to-word", [InputAssetSpec("1", "d.pdf", ".pdf", "u", local_path=digital_doc_pdf)], {"ocrMode": "off"}, {}),
            ("pdf-to-word (OCR)", [InputAssetSpec("1", "o.pdf", ".pdf", "u", local_path=fix["ocr_pdf"])], {"ocrMode": "force"}, {}),
            ("pdf-to-excel", [InputAssetSpec("1", "t.pdf", ".pdf", "u", local_path=table_pdf)], {"structure": "per_table"}, {}),
        ]

        rows = []
        for label, inputs, options, secrets in cases:
            tool_id = label.split(" ")[0]
            handler = registry.get(tool_id)
            with JobSandbox(tmp_path, f"bench_{tool_id}_{len(rows)}") as sb:
                t0 = time.perf_counter()
                res = await handler(
                    ConverterContext(
                        job_id=sb.job_id,
                        device_id="bench",
                        tool_id=tool_id,
                        sandbox=sb,
                        inputs=inputs,
                        options=options,
                        secrets=secrets,
                        emit_stage=_noop_stage,
                        check_cancelled=_noop_cancel,
                    )
                )
                elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                rss_mb = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)
                rows.append(
                    {
                        "tool": label,
                        "latencyMs": elapsed_ms,
                        "outputBytes": res.output_path.stat().st_size,
                        "peakProcessRssMb": rss_mb,
                    }
                )

        print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    asyncio.run(run_benchmarks())
