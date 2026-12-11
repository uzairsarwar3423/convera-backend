"""Tool 9: Excel to PDF (`excel-to-pdf`) using openpyxl + pandas + LibreOffice."""

from __future__ import annotations

import shutil
from pathlib import Path

import openpyxl
import pandas as pd

from convera_engine.converters.common import derive_output_filename
from convera_engine.core.errors import PermanentJobError
from convera_engine.core.registry import ConverterContext, ConverterResult
from convera_engine.libreoffice.runner import LibreOfficeRunner


def _csv_to_styled_xlsx(csv_path: Path, xlsx_path: Path) -> None:
    """Load CSV with UTF-8/latin-1 fallback into a clean auto-sized XLSX workbook."""
    df = None
    for enc in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            df = pd.read_csv(csv_path, dtype=str, keep_default_na=False, encoding=enc)
            break
        except UnicodeDecodeError:
            continue
    if df is None:
        raise PermanentJobError("CORRUPT_INPUT", "Unable to decode CSV character encoding.")

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    ws.append(list(df.columns))
    for row in df.itertuples(index=False, name=None):
        ws.append(list(row))

    for col in ws.columns:
        col_letter = col[0].column_letter
        max_len = max((len(str(cell.value or "")) for cell in col), default=8)
        ws.column_dimensions[col_letter].width = min(max(max_len + 3, 10), 48)

    wb.save(xlsx_path)


def _apply_xlsx_page_setup(
    xlsx_path: Path,
    *,
    orientation: str,
    fit_to_page: bool,
    show_gridlines: bool,
) -> None:
    wb = openpyxl.load_workbook(xlsx_path)
    for ws in wb.worksheets:
        if orientation == "portrait":
            ws.page_setup.orientation = ws.ORIENTATION_PORTRAIT
        elif orientation == "landscape":
            ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        else:
            ws.page_setup.orientation = (
                ws.ORIENTATION_LANDSCAPE if ws.max_column > 6 else ws.ORIENTATION_PORTRAIT
            )

        if fit_to_page:
            ws.sheet_properties.pageSetUpPr.fitToPage = True
            ws.page_setup.fitToWidth = 1
            ws.page_setup.fitToHeight = 0

        if ws.views.sheetView:
            ws.views.sheetView[0].showGridLines = show_gridlines

    wb.save(xlsx_path)


async def convert_excel_to_pdf(ctx: ConverterContext) -> ConverterResult:
    """Render .xlsx, .xls, and .csv spreadsheets into paginated PDFs."""
    src_spec = ctx.inputs[0]
    if src_spec.local_path is None:
        raise PermanentJobError("INVALID_FILE_FORMAT", "Missing local spreadsheet file.")

    orientation = str(ctx.options.get("orientation", "auto")).lower()
    fit_to_page = bool(ctx.options.get("fitToPage", True))
    show_gridlines = bool(ctx.options.get("showGridlines", True))

    await ctx.emit_stage("converting", "Preparing spreadsheet and rendering PDF...")

    work_input = src_spec.local_path
    ext = src_spec.extension.lower()
    if ext == ".csv":
        work_input = ctx.sandbox.scratch_dir / f"{src_spec.local_path.stem}.xlsx"
        _csv_to_styled_xlsx(src_spec.local_path, work_input)
        _apply_xlsx_page_setup(
            work_input,
            orientation=orientation,
            fit_to_page=fit_to_page,
            show_gridlines=show_gridlines,
        )
    elif ext == ".xlsx":
        work_input = ctx.sandbox.scratch_dir / f"{src_spec.local_path.stem}_prep.xlsx"
        shutil.copy2(src_spec.local_path, work_input)
        _apply_xlsx_page_setup(
            work_input,
            orientation=orientation,
            fit_to_page=fit_to_page,
            show_gridlines=show_gridlines,
        )

    runner = LibreOfficeRunner(timeout_seconds=150)
    generated = await runner.convert(
        work_input,
        ctx.sandbox.scratch_dir / "lo_out",
        "pdf",
        profile_base_dir=ctx.sandbox.scratch_dir,
    )

    out_name = derive_output_filename(
        ctx.options.get("outputFilename"), src_spec.filename, "", ".pdf"
    )
    out_path = ctx.sandbox.safe_output_path(out_name)
    shutil.move(str(generated), str(out_path))

    return ConverterResult(
        output_path=out_path,
        output_filename=out_name,
        output_extension=".pdf",
        output_mime_type="application/pdf",
        metadata={"orientation": orientation, "fitToPage": fit_to_page},
    )
