"""Comprehensive quality, editability, security, and visual regression tests for PDF<->Word."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import docx
import img2pdf
import numpy as np
import pikepdf
import pypdfium2 as pdfium
import pytest
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor
from PIL import Image, ImageDraw, ImageFont

from convera_engine.converters.pdf_docx.styling import StyledTextRun, append_hyperlink
from convera_engine.converters.pdf_to_word import convert_pdf_to_word
from convera_engine.converters.word_to_pdf import convert_word_to_pdf
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, InputAssetSpec
from convera_engine.core.sandbox import JobSandbox
from convera_engine.security.validators import validate_input_file, validate_output_file


async def _noop_stage(_stage: str, _msg: str | None = None, _progress: int | None = None) -> None:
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
        device_id="qa-suite",
        tool_id=tool_id,
        sandbox=sandbox,
        inputs=inputs,
        options=options or {},
        secrets={},
        emit_stage=_noop_stage,
        check_cancelled=_noop_cancel,
    )


def _render_pdf_pages_gray(pdf_path: Path, dpi: int = 96) -> list[np.ndarray]:
    doc = pdfium.PdfDocument(str(pdf_path))
    pages: list[np.ndarray] = []
    try:
        for i in range(len(doc)):
            page = doc[i]
            try:
                bm = page.render(scale=dpi / 72.0)
                try:
                    img = bm.to_pil().convert("L")
                    pages.append(np.asarray(img, dtype=np.float32) / 255.0)
                finally:
                    bm.close()
            finally:
                page.close()
    finally:
        doc.close()
    return pages


def _compute_visual_similarity(img_a: np.ndarray, img_b: np.ndarray) -> float:
    """Compute resized pixel-level structural correlation + L1 similarity in [0, 1]."""
    if img_a.shape != img_b.shape:
        pil_b = Image.fromarray((img_b * 255).astype(np.uint8)).resize(
            (img_a.shape[1], img_a.shape[0]), Image.Resampling.BILINEAR
        )
        img_b = np.asarray(pil_b, dtype=np.float32) / 255.0

    l1_sim = 1.0 - float(np.mean(np.abs(img_a - img_b)))
    a_mean = float(np.mean(img_a))
    b_mean = float(np.mean(img_b))
    a_std = float(np.std(img_a))
    b_std = float(np.std(img_b))
    if a_std > 1e-4 and b_std > 1e-4:
        corr = float(np.mean((img_a - a_mean) * (img_b - b_mean))) / (a_std * b_std)
        corr_norm = max(0.0, min(1.0, (corr + 1.0) * 0.5))
    else:
        corr_norm = l1_sim
    return round(0.55 * l1_sim + 0.45 * corr_norm, 4)


def _make_sample_png(path: Path, color: tuple[int, int, int] = (20, 90, 180)) -> Path:
    img = Image.new("RGB", (320, 180), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)
    draw.rectangle([(18, 18), (302, 162)], fill=color, outline=(15, 23, 42), width=4)
    img.save(path, format="PNG")
    return path


def _build_rich_docx(path: Path, image_path: Path) -> Path:
    doc = docx.Document()
    sec1 = doc.sections[0]
    sec1.page_width = Inches(8.27)  # A4
    sec1.page_height = Inches(11.69)
    sec1.header.paragraphs[0].add_run("Convera Confidential Header")
    ftr_p = sec1.footer.paragraphs[0]
    ftr_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    ftr_p.add_run("Footer Page ")

    h1 = doc.add_heading("Annual Financial Report", level=1)
    h1.runs[0].font.color.rgb = RGBColor(15, 23, 42)

    p1 = doc.add_paragraph()
    r1 = p1.add_run("Executive Summary: ")
    r1.bold = True
    r1.font.name = "Calibri"
    r1.font.size = Pt(11)
    r2 = p1.add_run("Revenue rose cleanly with italic highlight.")
    r2.italic = True
    r2.underline = True
    r2.font.color.rgb = RGBColor(29, 78, 216)

    append_hyperlink(
        p1,
        StyledTextRun(
            text=" Visit Portal",
            font_family="Calibri",
            font_size_pt=11.0,
            hyperlink_uri="https://convera.app",
        ),
    )

    for bullet_txt in ("First metric bullet", "Second metric bullet"):
        doc.add_paragraph(bullet_txt, style="List Bullet")

    for num_txt in ("Step one verification", "Step two verification"):
        doc.add_paragraph(num_txt, style="List Number")

    # Complex table with header shading & merged cell
    tbl = doc.add_table(rows=4, cols=3)
    tbl.style = "Table Grid"
    headers = ["Region", "Quarter", "Revenue"]
    for idx, h in enumerate(headers):
        c = tbl.cell(0, idx)
        c.text = h
        c.paragraphs[0].runs[0].bold = True
        c._tc.get_or_add_tcPr().append(parse_xml(f'<w:shd {nsdecls("w")} w:fill="E4E4E7"/>'))
    tbl.cell(1, 0).text = "EMEA"
    tbl.cell(1, 1).text = "Q4"
    tbl.cell(1, 2).text = "€1,250,000"
    tbl.cell(2, 0).text = "APAC"
    tbl.cell(2, 1).text = "Q4"
    tbl.cell(2, 2).text = "£980,000"
    tbl.cell(3, 0).merge(tbl.cell(3, 1))
    tbl.cell(3, 0).text = "Consolidated Total"
    tbl.cell(3, 2).text = "€2,230,000"

    pic_p = doc.add_paragraph()
    pic_p.add_run().add_picture(str(image_path), width=Inches(2.4))

    # Section 2: Landscape section with Unicode + multiple fonts + columns
    sec2 = doc.add_section(WD_SECTION.NEW_PAGE)
    sec2.orientation = WD_ORIENT.LANDSCAPE
    sec2.page_width = Inches(11.69)
    sec2.page_height = Inches(8.27)
    cols = OxmlElement("w:cols")
    cols.set(qn("w:num"), "2")
    cols.set(qn("w:space"), "360")
    sec2._sectPr.append(cols)

    doc.add_heading("Landscape Overview & Multilingual Notes", level=2)
    p_uni = doc.add_paragraph()
    ru1 = p_uni.add_run("Consolas code sample: SELECT * FROM jobs; — Accents: naïve résumé café. ")
    ru1.font.name = "Consolas"
    ru1.font.size = Pt(10.5)
    ru2 = p_uni.add_run("Urdu/Arabic script test: کنویرا دستاویز")
    ru2.font.name = "Segoe UI"
    ru2.font.size = Pt(11)

    doc.save(str(path))
    return path


def _make_pdf_from_draw(
    path: Path, pages_spec: list[tuple[float, float, list[dict[str, object]]]]
) -> Path:
    """Create crisp PDF fixtures with PDFium-compatible pure Report/pikepdf content streams."""
    with pikepdf.Pdf.new() as pdf:
        font_reg = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type1"),
                BaseFont=pikepdf.Name("/Helvetica"),
            )
        )
        font_bold = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type1"),
                BaseFont=pikepdf.Name("/Helvetica-Bold"),
            )
        )
        font_obl = pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name("/Font"),
                Subtype=pikepdf.Name("/Type1"),
                BaseFont=pikepdf.Name("/Helvetica-Oblique"),
            )
        )

        for w_pt, h_pt, ops in pages_spec:
            stream_lines: list[str] = []
            for op in ops:
                kind = op["kind"]
                if kind == "text":
                    font_ref = {"bold": "/F2", "italic": "/F3"}.get(str(op.get("style", "")), "/F1")
                    size = float(op.get("size", 11.0))
                    x = float(op["x"])
                    y_from_bottom = h_pt - float(op["y_top"])
                    rgb = op.get("rgb", (0.0, 0.0, 0.0))
                    txt = (
                        str(op["text"])
                        .replace("\\", "\\\\")
                        .replace("(", "\\(")
                        .replace(")", "\\)")
                    )
                    stream_lines.append(
                        f"BT {font_ref} {size:.1f} Tf {rgb[0]:.2f} {rgb[1]:.2f} {rgb[2]:.2f} rg "
                        f"1 0 0 1 {x:.1f} {y_from_bottom:.1f} Tm ({txt}) Tj ET"
                    )
                elif kind == "rect":
                    x = float(op["x"])
                    y_bot = h_pt - float(op["y_bot"])
                    rw = float(op["w"])
                    rh = float(op["h"])
                    fill = op.get("fill")
                    stroke = op.get("stroke")
                    if fill:
                        f0, f1, f2 = fill[0], fill[1], fill[2]
                        stream_lines.append(
                            f"q {f0:.2f} {f1:.2f} {f2:.2f} rg "
                            f"{x:.1f} {y_bot:.1f} {rw:.1f} {rh:.1f} re f Q"
                        )
                    if stroke:
                        s0, s1, s2 = stroke[0], stroke[1], stroke[2]
                        stream_lines.append(
                            f"q {s0:.2f} {s1:.2f} {s2:.2f} RG 1 w "
                            f"{x:.1f} {y_bot:.1f} {rw:.1f} {rh:.1f} re S Q"
                        )
                elif kind == "line":
                    x0 = float(op["x0"])
                    y0 = h_pt - float(op["y0"])
                    x1 = float(op["x1"])
                    y1 = h_pt - float(op["y1"])
                    stream_lines.append(
                        f"q 0.2 0.2 0.2 RG 0.8 w {x0:.1f} {y0:.1f} m {x1:.1f} {y1:.1f} l S Q"
                    )

            content_bytes = "\n".join(stream_lines).encode("latin-1", errors="replace")
            page_dict = pikepdf.Dictionary(
                Type=pikepdf.Name("/Page"),
                MediaBox=pikepdf.Array([0, 0, w_pt, h_pt]),
                Resources=pikepdf.Dictionary(
                    Font=pikepdf.Dictionary(F1=font_reg, F2=font_bold, F3=font_obl)
                ),
                Contents=pdf.make_stream(content_bytes),
            )
            pdf.pages.append(pikepdf.Page(page_dict))
        pdf.save(path)
    return path


async def test_word_to_pdf_rich_fidelity_sections_and_validation(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_w2p_rich") as sb:
        img = _make_sample_png(sb.safe_input_path("chart.png"))
        src_docx = _build_rich_docx(sb.safe_input_path("rich_report.docx"), img)
        validate_input_file(src_docx, ".docx")

        res = await convert_word_to_pdf(
            _ctx(
                sb,
                "word-to-pdf",
                [InputAssetSpec("f1", "rich_report.docx", ".docx", "u", local_path=src_docx)],
            )
        )
        validate_output_file(res.output_path, ".pdf")
        assert res.metadata["pages"] >= 2
        assert res.metadata["hasLandscapeSection"] is True

        with pikepdf.open(res.output_path) as out_pdf:
            mb0 = [float(x) for x in out_pdf.pages[0].MediaBox]
            mb_last = [float(x) for x in out_pdf.pages[-1].MediaBox]
            assert (mb0[2] - mb0[0]) < (mb0[3] - mb0[1])  # Page 1 portrait A4
            assert (mb_last[2] - mb_last[0]) > (mb_last[3] - mb_last[1])  # Section 2 landscape

        rendered = _render_pdf_pages_gray(res.output_path, dpi=96)
        assert len(rendered) >= 2
        # Ensure non-blank rendered content on both pages
        assert float(np.std(rendered[0])) > 0.03
        assert float(np.std(rendered[-1])) > 0.02


async def test_word_to_pdf_security_blocks_macros_and_strips_external_template(
    tmp_path: Path,
) -> None:
    with JobSandbox(tmp_path, "job_w2p_sec") as sb:
        # 1. Embedded VBA macro package rejected
        macro_docx = sb.safe_input_path("macro.docx")
        base_docx = sb.safe_input_path("base.docx")
        d = docx.Document()
        d.add_paragraph("Safe body")
        d.save(str(base_docx))

        with zipfile.ZipFile(base_docx, "r") as zin, zipfile.ZipFile(macro_docx, "w") as zout:
            for item in zin.infolist():
                zout.writestr(item, zin.read(item.filename))
            zout.writestr("word/vbaProject.bin", b"FAKE_VBA_BINARY")

        with pytest.raises(PermanentJobError) as exc:
            await convert_word_to_pdf(
                _ctx(
                    sb,
                    "word-to-pdf",
                    [InputAssetSpec("f1", "macro.docx", ".docx", "u", local_path=macro_docx)],
                )
            )
        assert exc.value.code == "UNSUPPORTED_FORMAT"

        # 2. External attachedTemplate link stripped while conversion succeeds cleanly
        ext_docx = sb.safe_input_path("ext_template.docx")
        with zipfile.ZipFile(base_docx, "r") as zin, zipfile.ZipFile(ext_docx, "w") as zout:
            for item in zin.infolist():
                zout.writestr(item, zin.read(item.filename))
            zout.writestr(
                "word/_rels/settings.xml.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rIdExt" '
                'Type="http://schemas.openxmlformats.org/officeDocument/'
                '2006/relationships/attachedTemplate" '
                'Target="https://evil.invalid/template.dotm" TargetMode="External"/>'
                "</Relationships>",
            )

        res = await convert_word_to_pdf(
            _ctx(
                sb,
                "word-to-pdf",
                [InputAssetSpec("f2", "ext_template.docx", ".docx", "u", local_path=ext_docx)],
            )
        )
        validate_output_file(res.output_path, ".pdf")
        assert res.metadata["strippedExternalRels"] == 1


async def test_pdf_to_word_roundtrip_visual_similarity_tables_images_and_orientation(
    tmp_path: Path,
) -> None:
    with JobSandbox(tmp_path, "job_p2w_rich") as sb:
        img = _make_sample_png(sb.safe_input_path("kpi.png"))
        src_docx = _build_rich_docx(sb.safe_input_path("source.docx"), img)

        # Render rich DOCX -> high-fidelity PDF first
        pdf_res = await convert_word_to_pdf(
            _ctx(
                sb,
                "word-to-pdf",
                [InputAssetSpec("f1", "source.docx", ".docx", "u", local_path=src_docx)],
            )
        )

        # Convert PDF -> DOCX via upgraded PDF to Word engine
        docx_res = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [InputAssetSpec("f2", "source.pdf", ".pdf", "u", local_path=pdf_res.output_path)],
                options={"ocrMode": "auto"},
            )
        )
        validate_output_file(docx_res.output_path, ".docx")
        assert docx_res.metadata["ocrPagesUsed"] == 0
        assert docx_res.metadata["tablesCount"] >= 1
        assert docx_res.metadata["imagesCount"] >= 1

        converted = docx.Document(str(docx_res.output_path))
        all_para_text = "\n".join(p.text for p in converted.paragraphs)
        all_table_text = "\n".join(
            cell.text for tbl in converted.tables for row in tbl.rows for cell in row.cells
        )

        # Verify structural editability: tables stay editable and are not duplicated as prose!
        assert len(converted.tables) >= 1
        assert "EMEA" in all_table_text
        assert "Consolidated Total" in all_table_text
        assert "Consolidated Total" not in all_para_text
        assert "Annual Financial Report" in all_para_text
        assert len(converted.inline_shapes) >= 1

        # Verify headers & footers preserved cleanly
        hdr_txt = converted.sections[0].header.paragraphs[0].text
        assert "Convera Confidential Header" in hdr_txt

        # Verify Portrait + Landscape sections preserved cleanly
        assert converted.sections[0].orientation == WD_ORIENT.PORTRAIT
        assert any(sec.orientation == WD_ORIENT.LANDSCAPE for sec in converted.sections)

        # Round-trip visual similarity check: PDF -> DOCX -> PDF compared against source PDF
        roundtrip_pdf = await convert_word_to_pdf(
            _ctx(
                sb,
                "word-to-pdf",
                [InputAssetSpec(
                    "f3", "roundtrip.docx", ".docx", "u", local_path=docx_res.output_path
                )],
            )
        )
        orig_imgs = _render_pdf_pages_gray(pdf_res.output_path, dpi=72)
        rt_imgs = _render_pdf_pages_gray(roundtrip_pdf.output_path, dpi=72)
        sim_p1 = _compute_visual_similarity(orig_imgs[0], rt_imgs[0])
        assert sim_p1 >= 0.72


async def test_pdf_to_word_two_column_reading_order_and_styles(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_p2w_cols") as sb:
        ops: list[dict[str, object]] = [
            {
                "kind": "text",
                "text": "Two Column Executive Brief",
                "x": 60,
                "y_top": 70,
                "size": 18,
                "style": "bold",
            },
            # Left column rows
            {
                "kind": "text",
                "text": "Left paragraph alpha line one",
                "x": 60,
                "y_top": 120,
                "size": 11,
            },
            {
                "kind": "text",
                "text": "Left paragraph alpha line two",
                "x": 60,
                "y_top": 136,
                "size": 11,
            },
            {
                "kind": "text",
                "text": "Left paragraph alpha line three",
                "x": 60,
                "y_top": 152,
                "size": 11,
            },
            {
                "kind": "text",
                "text": "Left paragraph alpha line four",
                "x": 60,
                "y_top": 168,
                "size": 11,
            },
            # Right column rows (same Y range!)
            {
                "kind": "text",
                "text": "Right paragraph beta line one",
                "x": 320,
                "y_top": 120,
                "size": 11,
            },
            {
                "kind": "text",
                "text": "Right paragraph beta line two",
                "x": 320,
                "y_top": 136,
                "size": 11,
            },
            {
                "kind": "text",
                "text": "Right paragraph beta line three",
                "x": 320,
                "y_top": 152,
                "size": 11,
            },
            {
                "kind": "text",
                "text": "Right paragraph beta line four",
                "x": 320,
                "y_top": 168,
                "size": 11,
            },
            # Color & underlined emphasis
            {
                "kind": "text",
                "text": "Important Blue Notice",
                "x": 60,
                "y_top": 220,
                "size": 12,
                "style": "bold",
                "rgb": (0.1, 0.3, 0.85),
            },
            {"kind": "line", "x0": 60, "y0": 223, "x1": 195, "y1": 223},
        ]
        pdf_path = _make_pdf_from_draw(sb.safe_input_path("two_col.pdf"), [(595.0, 842.0, ops)])

        res = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [InputAssetSpec("f1", "two_col.pdf", ".pdf", "u", local_path=pdf_path)],
                options={"ocrMode": "off"},
            )
        )
        validate_output_file(res.output_path, ".docx")
        out_doc = docx.Document(str(res.output_path))
        joined = "\n".join(p.text for p in out_doc.paragraphs)

        # Left column text must finish before right column text (no interleaving)
        left_end = joined.find("Left paragraph alpha line four")
        right_start = joined.find("Right paragraph beta line one")
        assert left_end != -1 and right_start != -1 and left_end < right_start

        # Verify section XML encodes 2 columns
        cols_nodes = out_doc.sections[0]._sectPr.findall(qn("w:cols"))
        assert cols_nodes and cols_nodes[0].get(qn("w:num")) == "2"

        # Verify blue bold run + underline recovered
        notice_runs = [
            r for p in out_doc.paragraphs for r in p.runs if "Important Blue Notice" in r.text
        ]
        assert notice_runs
        assert notice_runs[0].bold is True
        assert notice_runs[0].underline is True


async def test_pdf_to_word_mixed_digital_plus_scanned_ocr(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_p2w_mixed") as sb:
        # Build a raster scan block representing a scanned receipt/form section
        scan_img = Image.new("RGB", (900, 260), color=(255, 255, 255))
        d = ImageDraw.Draw(scan_img)
        font_path = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
        font = (
            ImageFont.truetype(font_path, 38)
            if Path(font_path).is_file()
            else ImageFont.load_default()
        )
        d.text((40, 90), "SCANNED RECEIPT TOTAL 480", fill=(0, 0, 0), font=font)
        scan_jpg_buf = io.BytesIO()
        scan_img.save(scan_jpg_buf, format="JPEG", quality=92)

        # Embed native JPEG image at bottom half + real digital text at top half inside PDF
        img_pdf_bytes = img2pdf.convert(scan_jpg_buf.getvalue())
        mixed_pdf = sb.safe_input_path("mixed.pdf")

        # Create clean 1-page PDF with digital header text + scanned raster block below
        with pikepdf.Pdf.open(io.BytesIO(img_pdf_bytes)) as img_src, pikepdf.Pdf.new() as out_pdf:
            page = out_pdf.add_blank_page(page_size=(595, 842))
            font_obj = out_pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica-Bold"),
                )
            )
            # Extract image XObject from img2pdf page
            src_xobjs = img_src.pages[0].Resources.XObject
            first_key = next(iter(src_xobjs.keys()))
            copied_xobj = out_pdf.copy_foreign(src_xobjs[first_key])
            page.Resources = pikepdf.Dictionary(
                Font=pikepdf.Dictionary(F1=font_obj),
                XObject=pikepdf.Dictionary(Im1=copied_xobj),
            )
            stream = (
                b"BT /F1 16 Tf 50 760 Td (DIGITAL INVOICE SUMMARY HEADER) Tj ET\n"
                b"BT /F1 11 Tf 50 725 Td (Searchable native digital line stays native.) Tj ET\n"
                b"q 480 0 0 180 55 440 cm /Im1 Do Q\n"
            )
            page.Contents = out_pdf.make_stream(stream)
            out_pdf.save(mixed_pdf)

        res = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [InputAssetSpec("f1", "mixed.pdf", ".pdf", "u", local_path=mixed_pdf)],
                options={"ocrMode": "auto"},
            )
        )
        validate_output_file(res.output_path, ".docx")
        assert "mixed" in res.metadata["strategiesUsed"]
        assert res.metadata["mixedOcrRegions"] == 1
        assert res.metadata["ocrPagesUsed"] == 1

        out_doc = docx.Document(str(res.output_path))
        full = "\n".join(p.text for p in out_doc.paragraphs).upper()
        assert "DIGITAL INVOICE SUMMARY HEADER" in full
        assert "SCANNED" in full or "RECEIPT" in full or "480" in full


async def test_pdf_to_word_scanned_table_reconstruction(tmp_path: Path) -> None:
    with JobSandbox(tmp_path, "job_p2w_scan_tbl") as sb:
        img = Image.new("RGB", (1100, 420), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        font_path = "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"
        font = (
            ImageFont.truetype(font_path, 34)
            if Path(font_path).is_file()
            else ImageFont.load_default()
        )
        draw.text((60, 40), "VENDOR SUMMARY", fill=(0, 0, 0), font=font)
        rows = [
            ("ITEM", "QTY", "TOTAL"),
            ("PAPER", "10", "120"),
            ("TONER", "4", "360"),
            ("BINDER", "8", "80"),
        ]
        for idx_r, (c1, c2, c3) in enumerate(rows):
            y = 120 + idx_r * 65
            draw.text((60, y), c1, fill=(0, 0, 0), font=font)
            draw.text((480, y), c2, fill=(0, 0, 0), font=font)
            draw.text((800, y), c3, fill=(0, 0, 0), font=font)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        scanned_pdf = sb.safe_input_path("scanned_table.pdf")
        scanned_pdf.write_bytes(img2pdf.convert(buf.getvalue()))

        res = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [InputAssetSpec("f1", "scanned_table.pdf", ".pdf", "u", local_path=scanned_pdf)],
                options={"ocrMode": "auto"},
            )
        )
        validate_output_file(res.output_path, ".docx")
        assert res.metadata["ocrPagesUsed"] == 1
        assert res.metadata["tablesCount"] >= 1
        out_doc = docx.Document(str(res.output_path))
        assert len(out_doc.tables) >= 1


async def test_pdf_to_word_stroked_outline_boxes_never_emit_black_shading(
    tmp_path: Path,
) -> None:
    """Outline rectangles drawn with `0 g` fill=False must stay white, never solid black."""
    with JobSandbox(tmp_path, "job_p2w_nobg_black") as sb:
        pdf_path = sb.safe_input_path("stroked_boxes.pdf")
        with pikepdf.Pdf.new() as p:
            page = p.add_blank_page(page_size=(595, 842))
            font = p.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica-Bold"),
                )
            )
            page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
            # Outer page frame + stroked header box + stroked 2x2 grid using `0 g` fill
            stream = (
                b"q 0 g 0 G 1 w 36 36 523 770 re S "
                b"50 710 495 30 re S "
                b"50 560 245 28 re S 295 560 250 28 re S "
                b"50 532 245 28 re S 295 532 250 28 re S Q\n"
                b"BT /F1 13 Tf 0 g 62 720 Td (BANK STATEMENT HEADER INSIDE BOX) Tj ET\n"
                b"BT /F1 10 Tf 0 g 62 570 Td (Date) Tj ET\n"
                b"BT /F1 10 Tf 0 g 307 570 Td (Balance) Tj ET\n"
                b"BT /F1 10 Tf 0 g 62 542 Td (2026-12-01) Tj ET\n"
                b"BT /F1 10 Tf 0 g 307 542 Td ($4,500.00) Tj ET\n"
                b"BT /F1 11 Tf 0 g 55 480 Td "
                b"(Summary narrative stays cleanly outside table frame.) Tj ET\n"
            )
            page.Contents = p.make_stream(stream)
            p.save(pdf_path)

        res = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [InputAssetSpec("f1", "stroked_boxes.pdf", ".pdf", "u", local_path=pdf_path)],
                options={"ocrMode": "off"},
            )
        )
        validate_output_file(res.output_path, ".docx")

        with zipfile.ZipFile(res.output_path, "r") as zf:
            doc_xml = zf.read("word/document.xml").decode("utf-8", errors="replace")
        assert 'w:fill="000000"' not in doc_xml

        out_doc = docx.Document(str(res.output_path))
        all_text = "\n".join(par.text for par in out_doc.paragraphs)
        table_text = "\n".join(c.text for t in out_doc.tables for row in t.rows for c in row.cells)
        combined = f"{all_text}\n{table_text}"
        assert "BANK STATEMENT HEADER INSIDE BOX" in combined
        assert "Summary narrative stays cleanly outside table frame." in all_text
        assert "$4,500.00" in combined


async def test_pdf_to_word_side_by_side_image_and_tab_alignment(tmp_path: Path) -> None:
    """Colorful embedded logos/photos must be preserved intact and align side-by-side cleanly."""
    with JobSandbox(tmp_path, "job_p2w_side_gfx") as sb:
        # Vivid blue/amber graphic logo
        logo = Image.new("RGB", (260, 140), color=(24, 90, 210))
        draw = ImageDraw.Draw(logo)
        draw.rectangle([(18, 18), (242, 122)], fill=(246, 190, 0), outline=(255, 255, 255), width=5)
        logo_jpg = io.BytesIO()
        logo.save(logo_jpg, format="JPEG", quality=92)
        logo_pdf_bytes = img2pdf.convert(logo_jpg.getvalue())

        # Transparent PNG embedded as well to verify white alpha compositing (no black corners)
        alpha_png = Image.new("RGBA", (180, 120), color=(0, 0, 0, 0))
        ad = ImageDraw.Draw(alpha_png)
        ad.ellipse([(30, 20), (150, 100)], fill=(22, 163, 74, 255))
        alpha_buf = io.BytesIO()
        alpha_png.save(alpha_buf, format="PNG")
        alpha_pdf_bytes = img2pdf.convert(alpha_buf.getvalue())

        src_pdf = sb.safe_input_path("side_by_side.pdf")
        with (
            pikepdf.Pdf.open(io.BytesIO(logo_pdf_bytes)) as lp,
            pikepdf.Pdf.open(io.BytesIO(alpha_pdf_bytes)) as ap,
            pikepdf.Pdf.new() as out_pdf,
        ):
            page = out_pdf.add_blank_page(page_size=(595, 842))
            font = out_pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica-Bold"),
                )
            )
            lp_xobjs = lp.pages[0].Resources.XObject
            ap_xobjs = ap.pages[0].Resources.XObject
            im1_src = lp_xobjs[next(iter(lp_xobjs.keys()))]
            im2_src = ap_xobjs[next(iter(ap_xobjs.keys()))]
            page.Resources = pikepdf.Dictionary(
                Font=pikepdf.Dictionary(F1=font),
                XObject=pikepdf.Dictionary(
                    Im1=out_pdf.copy_foreign(im1_src),
                    Im2=out_pdf.copy_foreign(im2_src),
                ),
            )
            stream = (
                b"BT /F1 16 Tf 50 755 Td (ACME HOLDINGS LLC) Tj ET\n"
                b"BT /F1 11 Tf 50 730 Td (100 Market Street, Suite 400) Tj ET\n"
                b"q 160 0 0 90 385 695 cm /Im1 Do Q\n"
                b"BT /F1 11 Tf 50 610 Td (Invoice Subtotal) Tj 420 0 Td ($1,250.00) Tj ET\n"
                b"q 140 0 0 90 55 440 cm /Im2 Do Q\n"
            )
            page.Contents = out_pdf.make_stream(stream)
            out_pdf.save(src_pdf)

        res = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [InputAssetSpec("f1", "side_by_side.pdf", ".pdf", "u", local_path=src_pdf)],
                options={"ocrMode": "auto"},
            )
        )
        validate_output_file(res.output_path, ".docx")
        assert res.metadata["imagesCount"] == 2
        assert res.metadata["mixedOcrRegions"] == 0

        with zipfile.ZipFile(res.output_path, "r") as zf:
            media_entries = [n for n in zf.namelist() if n.startswith("word/media/")]
            assert len(media_entries) == 2
            # Verify extracted bitmaps have white corners (no pitch-black alpha artifacts)
            for m_name in media_entries:
                if m_name.endswith(".png"):
                    with Image.open(io.BytesIO(zf.read(m_name))) as extracted_im:
                        rgb_im = extracted_im.convert("RGB")
                        corner = rgb_im.getpixel((2, 2))
                        assert corner[0] >= 245 and corner[1] >= 245 and corner[2] >= 245

        out_doc = docx.Document(str(res.output_path))
        tabbed_paras = [p for p in out_doc.paragraphs if "Invoice Subtotal" in p.text]
        assert tabbed_paras and "\t" in tabbed_paras[0].text
        assert "$1,250.00" in tabbed_paras[0].text
        assert len(out_doc.tables) >= 1  # borderless grid holding ACME header + Im1 logo


async def test_pdf_to_word_horizontal_rule_table_and_qa_report(tmp_path: Path) -> None:
    """Financial H-rule tables extract as editable Word tables with separated QA metrics."""
    with JobSandbox(tmp_path, "job_p2w_hrule_qa") as sb:
        src_pdf = sb.safe_input_path("hrule_statement.pdf")
        with pikepdf.Pdf.new() as pdf:
            page = pdf.add_blank_page(page_size=(595, 842))
            font = pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica-Bold"),
                )
            )
            page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
            stream = (
                b"0.93 0.94 0.96 rg 50 718 495 22 re f\n"
                b"0 0 0 rg BT /F1 11 Tf 60 725 Td (Date) Tj 140 0 Td (Item) Tj "
                b"230 0 Td (Amount) Tj ET\n"
                b"0.75 0.78 0.82 RG 1 w 50 716 m 545 716 l S\n"
                b"BT /F1 10 Tf 60 698 Td (2026-11-01) Tj 140 0 Td (Hosting) Tj "
                b"230 0 Td ($450.00) Tj ET\n"
                b"50 690 m 545 690 l S\n"
                b"BT /F1 10 Tf 60 672 Td (2026-11-05) Tj 140 0 Td (Storage) Tj "
                b"230 0 Td ($120.00) Tj ET\n"
                b"50 664 m 545 664 l S\n"
                b"BT /F1 10 Tf 60 646 Td (Total) Tj 370 0 Td ($570.00) Tj ET\n"
                b"50 638 m 545 638 l S\n"
            )
            page.Contents = pdf.make_stream(stream)
            pdf.save(src_pdf)

        res = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [InputAssetSpec("f1", "hrule_statement.pdf", ".pdf", "u", local_path=src_pdf)],
                options={"ocrMode": "off"},
            )
        )
        validate_output_file(res.output_path, ".docx")
        assert res.metadata["tablesCount"] >= 1
        qr = res.metadata.get("qualityReport")
        assert isinstance(qr, dict)
        assert qr["origPages"] == 1
        assert qr["convertedPages"] == 1
        assert qr["pageParity"] is True
        assert qr["editabilityScore"] >= 0.85

        out_doc = docx.Document(str(res.output_path))
        table_text = " ".join(
            cell.text for tbl in out_doc.tables for row in tbl.rows for cell in row.cells
        )
        assert "$450.00" in table_text and "$570.00" in table_text


async def test_pdf_to_word_superscript_sanitization_and_slide_protection(tmp_path: Path) -> None:
    """Superscripts stay on the anchor line, XML NULL chars are stripped, slides avoid chopping."""
    with JobSandbox(tmp_path, "job_p2w_sup_slide") as sb:
        src_pdf = sb.safe_input_path("slide_math.pdf")
        with pikepdf.Pdf.new() as pdf:
            page = pdf.add_blank_page(page_size=(612, 792))
            font = pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica"),
                )
            )
            page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
            stream = (
                b"0.8 0.8 0.8 RG 1 w 40 300 520 420 re S\n"
                b"0 0 0 rg BT /F1 18 Tf 80 650 Td (Algorithm Complexity\\000) Tj ET\n"
                b"BT /F1 12 Tf 80 600 Td (Time bound is O\\(n) Tj /F1 7 Tf 0 4 Td (2) Tj "
                b"/F1 12 Tf 0 -4 Td (\\) on worst input.) Tj ET\n"
                b"BT /F1 12 Tf 80 555 Td (* First bullet point with details) Tj ET\n"
                b"BT /F1 12 Tf 80 530 Td (* Second bullet point with details) Tj ET\n"
            )
            page.Contents = pdf.make_stream(stream)
            pdf.save(src_pdf)

        res = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [InputAssetSpec("f1", "slide_math.pdf", ".pdf", "u", local_path=src_pdf)],
                options={"ocrMode": "off", "qaMode": "off"},
            )
        )
        validate_output_file(res.output_path, ".docx")
        assert res.metadata["tablesCount"] == 0
        out_doc = docx.Document(str(res.output_path))
        full_text = "\n".join(p.text for p in out_doc.paragraphs)
        assert "Algorithm Complexity" in full_text
        sup_runs = [r for p in out_doc.paragraphs for r in p.runs if r.font.superscript]
        assert any(r.text.strip() == "2" for r in sup_runs)


async def test_pdf_to_word_chromatic_diagram_uses_strategy_b_visual_fallback(
    tmp_path: Path,
) -> None:
    """Colored landscape diagram sheets preserve exact visual layer instead of OCR noise."""
    with JobSandbox(tmp_path, "job_p2w_diag_b") as sb:
        img = Image.new("RGB", (792, 612), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle((40, 30, 750, 95), fill=(30, 120, 90))
        draw.ellipse((140, 210, 300, 370), outline=(220, 60, 40), width=6, fill=(255, 235, 230))
        draw.ellipse((460, 210, 620, 370), outline=(40, 90, 210), width=6, fill=(230, 240, 255))
        draw.line((300, 290, 460, 290), fill=(20, 20, 20), width=5)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        diag_pdf = sb.safe_input_path("state_diagram.pdf")
        diag_pdf.write_bytes(img2pdf.convert(buf.getvalue()))

        res = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [InputAssetSpec("f1", "state_diagram.pdf", ".pdf", "u", local_path=diag_pdf)],
                options={"ocrMode": "auto"},
            )
        )
        validate_output_file(res.output_path, ".docx")
        assert res.metadata["visualFallbackPages"] == [0]
        assert res.metadata["ocrPagesUsed"] == 0
        qr = res.metadata.get("qualityReport")
        assert isinstance(qr, dict)
        assert qr["pageParity"] is True
        assert qr["editabilityScore"] == pytest.approx(0.15, abs=0.05)
        assert qr["visualSimilarity"] >= 0.70


def test_build_runs_from_chars_does_not_split_tracked_letters() -> None:
    """Tracked characters with explicit PDF spaces must stay intact without extra spaces."""
    from convera_engine.converters.pdf_docx.tables import build_runs_from_chars

    word1 = "Quarterly"
    word2 = "Report"
    chars: list[dict[str, object]] = []
    x = 50.0
    # 12pt font with 2.9pt inter-letter tracking (above old 2.64pt threshold) + explicit space
    for ch in word1:
        chars.append(
            {
                "text": ch,
                "x0": x,
                "x1": x + 6.0,
                "top": 100.0,
                "bottom": 112.0,
                "size": 12.0,
                "fontname": "Helvetica",
            }
        )
        x += 8.9
    chars.append(
        {
            "text": " ",
            "x0": x,
            "x1": x + 3.5,
            "top": 100.0,
            "bottom": 112.0,
            "size": 12.0,
            "fontname": "Helvetica",
        }
    )
    x += 4.0
    for ch in word2:
        chars.append(
            {
                "text": ch,
                "x0": x,
                "x1": x + 6.0,
                "top": 100.0,
                "bottom": 112.0,
                "size": 12.0,
                "fontname": "Helvetica",
            }
        )
        x += 8.9

    runs, _, _, _ = build_runs_from_chars(chars, [], [])
    rendered = "".join(r.text for r in runs)
    assert rendered == "Quarterly Report"


async def test_pdf_to_word_multi_segment_line_does_not_scatter_words(tmp_path: Path) -> None:
    """Three horizontally separated segments on a line must not emit spurious right-tab jumps."""
    with JobSandbox(tmp_path, "job_p2w_3seg") as sb:
        src_pdf = sb.safe_input_path("three_segments.pdf")
        with pikepdf.Pdf.new() as pdf:
            page = pdf.add_blank_page(page_size=(595, 842))
            font = pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica"),
                )
            )
            page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
            stream = (
                b"BT /F1 11 Tf 50 740 Td (Section Alpha) Tj "
                b"170 0 Td (Status Active) Tj "
                b"170 0 Td (Region West) Tj ET\n"
                b"BT /F1 11 Tf 50 700 Td "
                b"(Normal body paragraph flows cleanly across the line.) Tj ET\n"
            )
            page.Contents = pdf.make_stream(stream)
            pdf.save(src_pdf)

        res = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [InputAssetSpec("f1", "three_segments.pdf", ".pdf", "u", local_path=src_pdf)],
                options={"ocrMode": "off", "qaMode": "off", "engine": "native"},
            )
        )
        validate_output_file(res.output_path, ".docx")
        out_doc = docx.Document(str(res.output_path))
        all_text = "\n".join(p.text for p in out_doc.paragraphs)
        assert "Section Alpha" in all_text
        assert "Status Active" in all_text
        assert "Region West" in all_text
        assert "Normal body paragraph flows cleanly across the line." in all_text
        # 3-segment line must not be collapsed into a single-tab right-aligned jump
        seg_paras = [p for p in out_doc.paragraphs if "Section Alpha" in p.text]
        assert seg_paras and "\t" not in seg_paras[0].text


async def test_pdf_to_word_book_cover_image_plus_digital_prose_uses_pdf2docx(
    tmp_path: Path,
) -> None:
    """A full-page cover image on page 1 must stay intact and not block pdf2docx."""
    with JobSandbox(tmp_path, "job_p2w_book_cover") as sb:
        cover_img = Image.new("RGB", (595, 842), color=(24, 34, 58))
        d = ImageDraw.Draw(cover_img)
        d.rectangle((70, 140, 525, 700), outline=(230, 195, 110), width=6)
        buf = io.BytesIO()
        cover_img.save(buf, format="JPEG", quality=90)
        cover_pdf_bytes = img2pdf.convert(buf.getvalue())

        book_pdf = sb.safe_input_path("book_with_cover.pdf")
        with pikepdf.Pdf.open(io.BytesIO(cover_pdf_bytes)) as cover_src, pikepdf.Pdf.new() as out:
            out.pages.append(cover_src.pages[0])
            font_bold = out.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica-Bold"),
                )
            )
            font_reg = out.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name("/Font"),
                    Subtype=pikepdf.Name("/Type1"),
                    BaseFont=pikepdf.Name("/Helvetica"),
                )
            )
            for p_idx in range(2):
                page = out.add_blank_page(page_size=(595, 842))
                page.Resources = pikepdf.Dictionary(
                    Font=pikepdf.Dictionary(F1=font_bold, F2=font_reg)
                )
                stream = (
                    f"BT /F1 18 Tf 180 740 Td (CHAPTER {p_idx + 1}) Tj ET\n"
                    "BT /F2 11 Tf 72 680 Td "
                    "(Solitude is not emptiness; it is the quiet room where clarity returns.) "
                    "Tj ET\n"
                ).encode("ascii")
                page.Contents = out.make_stream(stream)
            out.save(book_pdf)

        res = await convert_pdf_to_word(
            _ctx(
                sb,
                "pdf-to-word",
                [InputAssetSpec("f1", "book_with_cover.pdf", ".pdf", "u", local_path=book_pdf)],
                options={"ocrMode": "auto", "qaMode": "off"},
            )
        )
        validate_output_file(res.output_path, ".docx")
        assert res.metadata.get("engine") == "pdf2docx"
        assert res.metadata.get("ocrPagesUsed") == 0
        assert res.metadata.get("pageKinds", {}).get("0") == "digital_image_page"
        assert res.metadata.get("imagesCount", 0) >= 1

        out_doc = docx.Document(str(res.output_path))
        joined = "\n".join(p.text for p in out_doc.paragraphs)
        assert "CHAPTER 1" in joined
        assert "CHAPTER 2" in joined
        assert "Solitude is not emptiness" in joined



