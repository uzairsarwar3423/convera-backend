"""Shared CPU-friendly ONNX RapidOCR helper with adaptive preprocessing & region OCR."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import pypdfium2 as pdfium
from rapidocr_onnxruntime import RapidOCR


@dataclass(frozen=True, slots=True)
class OcrLine:
    """Single detected OCR text span in page-pixel coordinates."""

    x_min: float
    y_min: float
    x_max: float
    y_max: float
    text: str
    confidence: float


@lru_cache(maxsize=1)
def get_ocr_engine() -> RapidOCR:
    """Lazily instantiate and cache one RapidOCR ONNX engine per worker process."""
    return RapidOCR()


def warmup_ocr_engine() -> None:
    """Pre-initialize ONNX OCR runtime safely during worker startup."""
    _ = get_ocr_engine()


def _preprocess_scan_array(img_rgb: np.ndarray) -> np.ndarray:
    """Apply fast contrast enhancement and subtle deskew only when warranted."""
    gray = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2GRAY)

    # Deskew subtle camera/scanner tilt (0.6deg..12deg) using foreground pixel minAreaRect
    if gray.shape[0] > 80 and gray.shape[1] > 80:
        inv = 255 - gray
        _, thresh = cv2.threshold(inv, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        coords = np.column_stack(np.where(thresh > 0))
        if len(coords) > 250:
            # Sample up to 20k points for speed
            if len(coords) > 20_000:
                step = max(len(coords) // 20_000, 1)
                coords = coords[::step]
            rect = cv2.minAreaRect(coords[:, ::-1].astype(np.float32))
            angle = rect[-1]
            if angle < -45:
                angle = 90 + angle
            elif angle > 45:
                angle = angle - 90
            if 0.6 < abs(angle) < 12.0:
                h, w = img_rgb.shape[:2]
                center = (w / 2.0, h / 2.0)
                mat = cv2.getRotationMatrix2D(center, angle, 1.0)
                img_rgb = cv2.warpAffine(
                    img_rgb,
                    mat,
                    (w, h),
                    flags=cv2.INTER_CUBIC,
                    borderMode=cv2.BORDER_REPLICATE,
                )
                gray = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2GRAY)

    # Boost contrast lightly only on washed-out / low-contrast scans
    std = float(np.std(gray))
    if std < 42.0:
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        enhanced = clahe.apply(gray)
        return cv2.cvtColor(enhanced, cv2.COLOR_GRAY2RGB)

    return img_rgb


def _parse_raw_ocr_results(
    raw_results: list[object] | None,
    *,
    offset_x: float = 0.0,
    offset_y: float = 0.0,
) -> list[OcrLine]:
    if not raw_results:
        return []

    lines: list[OcrLine] = []
    for entry in raw_results:
        box, text, conf = entry  # type: ignore[misc]
        xs = [float(pt[0]) + offset_x for pt in box]
        ys = [float(pt[1]) + offset_y for pt in box]
        cleaned = str(text).strip()
        if cleaned:
            lines.append(
                OcrLine(
                    x_min=min(xs),
                    y_min=min(ys),
                    x_max=max(xs),
                    y_max=max(ys),
                    text=cleaned,
                    confidence=float(conf),
                )
            )

    lines.sort(key=lambda item: (round(item.y_min / 12.0), item.x_min))
    return lines


def _render_page_array(
    pdf_path: Path,
    page_index: int,
    *,
    dpi: int = 220,
) -> tuple[np.ndarray, float, float]:
    """Render a PDF page to an RGB NumPy array; returns (img_np, page_w_pt, page_h_pt)."""
    pdf_doc = pdfium.PdfDocument(str(pdf_path))
    try:
        page = pdf_doc[page_index]
        try:
            page_w_pt = float(page.get_width())
            page_h_pt = float(page.get_height())
            scale = dpi / 72.0
            try:
                bitmap = page.render(scale=scale, fill_color=(255, 255, 255, 255))
            except TypeError:
                bitmap = page.render(scale=scale)
            try:
                from PIL import Image

                raw_pil = bitmap.to_pil()
                if raw_pil.mode in ("RGBA", "LA") or "transparency" in raw_pil.info:
                    rgba = raw_pil.convert("RGBA")
                    white_canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                    pil_img = Image.alpha_composite(white_canvas, rgba).convert("RGB")
                else:
                    pil_img = raw_pil.convert("RGB")
                img_np = np.asarray(pil_img)
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        pdf_doc.close()

    return img_np, page_w_pt, page_h_pt


def ocr_pdf_page(pdf_path: Path, page_index: int, *, dpi: int = 220) -> list[OcrLine]:
    """Rasterize a single PDF page via PDFium and extract sorted OCR lines."""
    img_np, _, _ = _render_page_array(pdf_path, page_index, dpi=dpi)
    processed = _preprocess_scan_array(img_np)
    engine = get_ocr_engine()
    raw_results, _ = engine(processed)
    return _parse_raw_ocr_results(raw_results)


def ocr_pdf_page_with_geometry(
    pdf_path: Path,
    page_index: int,
    *,
    dpi: int = 220,
    crop_bbox_pt: tuple[float, float, float, float] | None = None,
) -> tuple[list[OcrLine], int, int]:
    """Run OCR on a whole page or cropped pt bbox; returns (lines_in_pt, img_w, img_h)."""
    img_np, page_w_pt, page_h_pt = _render_page_array(pdf_path, page_index, dpi=dpi)
    img_h, img_w = img_np.shape[:2]
    scale_x = img_w / max(page_w_pt, 1.0)
    scale_y = img_h / max(page_h_pt, 1.0)

    offset_x_px = 0
    offset_y_px = 0
    target_np = img_np

    if crop_bbox_pt is not None:
        x0, top, x1, bottom = crop_bbox_pt
        px0 = max(0, int(x0 * scale_x) - 4)
        py0 = max(0, int(top * scale_y) - 4)
        px1 = min(img_w, int(x1 * scale_x) + 4)
        py1 = min(img_h, int(bottom * scale_y) + 4)
        if px1 - px0 < 16 or py1 - py0 < 16:
            return [], img_w, img_h
        offset_x_px = px0
        offset_y_px = py0
        target_np = img_np[py0:py1, px0:px1]

    processed = _preprocess_scan_array(target_np)
    engine = get_ocr_engine()
    raw_results, _ = engine(processed)
    px_lines = _parse_raw_ocr_results(raw_results, offset_x=offset_x_px, offset_y=offset_y_px)

    # Convert pixel coordinates cleanly to PDF points (72 DPI) for unified layout builder
    pt_lines = [
        OcrLine(
            x_min=line.x_min / scale_x,
            y_min=line.y_min / scale_y,
            x_max=line.x_max / scale_x,
            y_max=line.y_max / scale_y,
            text=line.text,
            confidence=line.confidence,
        )
        for line in px_lines
    ]
    return pt_lines, img_w, img_h
