"""Tool 10: PDF to Excel (`pdf-to-excel`) using pdfplumber + RapidOCR + openpyxl."""

from __future__ import annotations

import re

import openpyxl
import pdfplumber
from openpyxl.styles import Font

from convera_engine.converters.common import derive_output_filename
from convera_engine.converters.ocr_helper import OcrLine, ocr_pdf_page
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult

MAX_EXCEL_PDF_PAGES = 100
MAX_OCR_PAGES = 30
NUMERIC_RE = re.compile(r"^-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")


def _coerce_cell_value(raw: str) -> str | int | float:
    text = raw.strip()
    if not text:
        return ""
    # Preserve leading zeros (e.g. ZIP codes, IDs) as strings
    if len(text) > 1 and text[0] == "0" and text[1].isdigit():
        return text
    if NUMERIC_RE.match(text):
        cleaned = text.replace(",", "")
        try:
            return float(cleaned) if "." in cleaned else int(cleaned)
        except ValueError:
            return text
    return text


def _cluster_ocr_lines_to_table(ocr_lines: list[OcrLine]) -> list[list[str]]:
    """Cluster OCR text spans into rows & columns using Y/X bounding-box proximity."""
    if not ocr_lines:
        return []

    rows_raw: list[list[OcrLine]] = []
    sorted_by_y = sorted(ocr_lines, key=lambda s: (s.y_min + s.y_max) / 2.0)

    for span in sorted_by_y:
        cy = (span.y_min + span.y_max) / 2.0
        if not rows_raw:
            rows_raw.append([span])
            continue
        prev_cy = sum((s.y_min + s.y_max) / 2.0 for s in rows_raw[-1]) / len(rows_raw[-1])
        if abs(cy - prev_cy) <= 18.0:
            rows_raw[-1].append(span)
        else:
            rows_raw.append([span])

    # Keep only rows that look multi-column (>= 2 cells) to avoid header/footer prose noise
    multi_rows = [sorted(r, key=lambda s: s.x_min) for r in rows_raw if len(r) >= 2]
    if len(multi_rows) < 2:
        return []

    # Build column X-anchors
    anchors: list[float] = []
    for row in multi_rows:
        for span in row:
            if not any(abs(span.x_min - a) <= 45.0 for a in anchors):
                anchors.append(span.x_min)
    anchors.sort()

    matrix: list[list[str]] = []
    for row in multi_rows:
        cells = [""] * len(anchors)
        for span in row:
            col_idx = min(range(len(anchors)), key=lambda i: abs(anchors[i] - span.x_min))
            cells[col_idx] = f"{cells[col_idx]} {span.text}".strip()
        matrix.append(cells)

    return matrix


def _write_table_to_sheet(ws, table_rows: list[list[str]], *, start_row: int = 1) -> int:
    bold_font = Font(bold=True)
    current_row = start_row
    for r_idx, row in enumerate(table_rows):
        for c_idx, val in enumerate(row, start=1):
            cell = ws.cell(row=current_row, column=c_idx, value=_coerce_cell_value(val))
            if r_idx == 0:
                cell.font = bold_font
        current_row += 1
    return current_row


async def convert_pdf_to_excel(ctx: ConverterContext) -> ConverterResult:
    """Detect and extract tables from digital or scanned PDFs into an .xlsx workbook."""
    src_spec = ctx.inputs[0]
    if src_spec.local_path is None:
        raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local PDF file.")

    structure = str(ctx.options.get("structure", "per_table")).lower()
    if structure not in {"per_table", "single_sheet"}:
        raise PermanentJobError("VALIDATION_ERROR", f"Unsupported structure: {structure!r}")

    ocr_mode = str(ctx.options.get("ocrMode", "auto")).lower()
    if ocr_mode not in {"auto", "force"}:
        raise PermanentJobError("VALIDATION_ERROR", f"Unsupported ocrMode: {ocr_mode!r}")

    await ctx.emit_stage("converting", "Extracting tables from PDF...")

    extracted_tables: list[tuple[int, list[list[str]]]] = []
    ocr_pages_used = 0

    with pdfplumber.open(str(src_spec.local_path)) as pdf:
        if len(pdf.pages) > MAX_EXCEL_PDF_PAGES:
            raise PermanentJobError(
                "PAGE_LIMIT_EXCEEDED",
                (
                    f"PDF has {len(pdf.pages)} pages; "
                    f"PDF to Excel allows at most {MAX_EXCEL_PDF_PAGES}."
                ),
            )

        for idx, page in enumerate(pdf.pages):
            await ctx.check_cancelled()
            raw_text = (page.extract_text() or "").strip()
            use_ocr = ocr_mode == "force" or (ocr_mode == "auto" and len(raw_text) < 20)

            if use_ocr:
                ocr_pages_used += 1
                if ocr_pages_used > MAX_OCR_PAGES:
                    raise PermanentJobError(
                        "OCR_PAGE_LIMIT_EXCEEDED",
                        f"OCR processing is limited to {MAX_OCR_PAGES} scanned pages per job.",
                    )
                ocr_lines = ocr_pdf_page(src_spec.local_path, idx, dpi=220)
                ocr_table = _cluster_ocr_lines_to_table(ocr_lines)
                if ocr_table:
                    extracted_tables.append((idx + 1, ocr_table))
                continue

            page_tables = page.extract_tables() or []
            if not page_tables:
                # Fallback to text-strategy extraction for borderless whitespace-aligned tables
                page_tables = (
                    page.extract_tables(
                        table_settings={
                            "vertical_strategy": "text",
                            "horizontal_strategy": "text",
                        }
                    )
                    or []
                )

            for raw_tbl in page_tables:
                clean = [
                    [str(cell or "").strip() for cell in row]
                    for row in raw_tbl
                    if row and any(str(cell or "").strip() for cell in row)
                ]
                if len(clean) >= 2 and max(len(r) for r in clean) >= 2:
                    extracted_tables.append((idx + 1, clean))

    if not extracted_tables:
        raise PermanentJobError(
            "NO_TABLES_DETECTED",
            "No structured tables could be detected in this PDF document.",
        )

    wb = openpyxl.Workbook()
    default_ws = wb.active

    if structure == "single_sheet":
        default_ws.title = "Extracted Tables"
        row_cursor = 1
        for _page_num, tbl_rows in extracted_tables:
            row_cursor = _write_table_to_sheet(default_ws, tbl_rows, start_row=row_cursor)
            row_cursor += 1
        sheets_to_fit = [default_ws]
    else:
        wb.remove(default_ws)
        sheets_to_fit = []
        for tbl_idx, (page_num, tbl_rows) in enumerate(extracted_tables, start=1):
            ws = wb.create_sheet(title=f"P{page_num}_Table{tbl_idx}"[:31])
            _write_table_to_sheet(ws, tbl_rows, start_row=1)
            ws.freeze_panes = "A2"
            sheets_to_fit.append(ws)

    for ws in sheets_to_fit:
        for col in ws.columns:
            col_letter = col[0].column_letter
            max_len = max((len(str(c.value or "")) for c in col), default=8)
            ws.column_dimensions[col_letter].width = min(max(max_len + 3, 10), 48)

    out_name = derive_output_filename(
        ctx.options.get("outputFilename"), src_spec.filename, "", ".xlsx"
    )
    out_path = ctx.sandbox.safe_output_path(out_name)
    wb.save(str(out_path))

    return ConverterResult(
        output_path=out_path,
        output_filename=out_name,
        output_extension=".xlsx",
        output_mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        metadata={
            "tablesExtracted": len(extracted_tables),
            "ocrPagesUsed": ocr_pages_used,
            "structure": structure,
        },
    )
