"""Embedded image and complex vector diagram extraction without unnecessary recompression."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pdfplumber
import pikepdf
import pypdfium2 as pdfium
from PIL import Image

from convera_engine.converters.pdf_docx.tables import ExtractedTableSpec


@dataclass(frozen=True, slots=True)
class ExtractedGraphic:
    """Extracted raster image or non-reconstructable vector diagram crop in page coordinates."""

    bbox: tuple[float, float, float, float]
    image_path: Path
    width_pt: float
    height_pt: float
    is_diagram_fallback: bool = False


def _bbox_intersects_any(
    bbox: tuple[float, float, float, float],
    boxes: list[tuple[float, float, float, float]],
    *,
    pad: float = 2.0,
) -> bool:
    for b in boxes:
        if not (
            bbox[2] <= b[0] + pad
            or bbox[0] >= b[2] - pad
            or bbox[3] <= b[1] + pad
            or bbox[1] >= b[3] - pad
        ):
            return True
    return False


def _try_extract_lossless_jpeg(
    pike_page: pikepdf.Page,
    xobject_name: str,
    dest_dir: Path,
    seq_idx: int,
) -> Path | None:
    """Extract raw DCTDecode JPEG bytes straight from XObject when upright & RGB/Gray."""
    try:
        resources = pike_page.get("/Resources")
        if not resources or "/XObject" not in resources:
            return None
        xobjs = resources["/XObject"]
        key = xobject_name if str(xobject_name).startswith("/") else f"/{xobject_name}"
        if key not in xobjs:
            return None
        obj = xobjs[key]
        if str(obj.get("/Subtype")) != "/Image":
            return None
        filt = obj.get("/Filter")
        if str(filt) != "/DCTDecode":
            return None
        if "/SMask" in obj or "/Mask" in obj or "/Decode" in obj:
            return None
        cs = str(obj.get("/ColorSpace", ""))
        if cs not in {"/DeviceRGB", "/DeviceGray"}:
            return None
        raw_bytes = obj.read_raw_bytes()
        if not raw_bytes or not raw_bytes.startswith(b"\xff\xd8\xff"):
            return None
        out = dest_dir / f"img_{seq_idx:04d}.jpg"
        out.write_bytes(raw_bytes)
        return out
    except Exception:
        return None


def _detect_stacked_box_diagrams(
    page: pdfplumber.page.Page,
    *,
    excluded_boxes: list[tuple[float, float, float, float]],
) -> list[tuple[float, float, float, float]]:
    """Detect clustered vector box diagrams (layered architecture stacks, flowcharts) cleanly."""
    page_w = float(page.width)
    page_h = float(page.height)
    rects = page.rects or []
    candidate_boxes: list[tuple[float, float, float, float]] = []
    for r in rects:
        rx0 = float(r.get("x0", 0.0))
        ry0 = float(r.get("top", 0.0))
        rx1 = float(r.get("x1", 0.0))
        ry1 = float(r.get("bottom", 0.0))
        rw = rx1 - rx0
        rh = ry1 - ry0
        # Exclude full-page slide canvas rectangles & hairline rules
        if rw < 24.0 or rh < 8.0 or (rw >= page_w * 0.45 and rh >= page_h * 0.25):
            continue
        if _bbox_intersects_any((rx0, ry0, rx1, ry1), excluded_boxes, pad=1.0):
            continue
        candidate_boxes.append((rx0, ry0, rx1, ry1))

    if len(candidate_boxes) < 4:
        return []

    clusters: list[tuple[list[float], int]] = []
    for x0, top, x1, bot in sorted(candidate_boxes, key=lambda b: (b[1], b[0])):
        merged = False
        for idx_c, (cl, cnt) in enumerate(clusters):
            if not (
                x1 < cl[0] - 28.0
                or x0 > cl[2] + 28.0
                or bot < cl[1] - 28.0
                or top > cl[3] + 28.0
            ):
                cl[0] = min(cl[0], x0)
                cl[1] = min(cl[1], top)
                cl[2] = max(cl[2], x1)
                cl[3] = max(cl[3], bot)
                clusters[idx_c] = (cl, cnt + 1)
                merged = True
                break
        if not merged:
            clusters.append(([x0, top, x1, bot], 1))

    out: list[tuple[float, float, float, float]] = []
    for cl, cnt in clusters:
        cw = cl[2] - cl[0]
        ch = cl[3] - cl[1]
        if cnt >= 4 and cw >= 60.0 and ch >= 45.0 and cw <= page_w * 0.85 and ch <= page_h * 0.72:
            out.append(
                (
                    max(0.0, cl[0] - 6.0),
                    max(0.0, cl[1] - 6.0),
                    min(page_w, cl[2] + 6.0),
                    min(page_h, cl[3] + 6.0),
                )
            )
    return out


def _detect_complex_diagram_boxes(
    page: pdfplumber.page.Page,
    *,
    excluded_boxes: list[tuple[float, float, float, float]],
) -> list[tuple[float, float, float, float]]:
    """Detect dense non-table curve/graphic clusters where vector raster fallback adds fidelity."""
    curves = page.curves or []
    if len(curves) < 35:
        return []

    filtered = [
        (float(c["x0"]), float(c["top"]), float(c["x1"]), float(c["bottom"]))
        for c in curves
        if float(c["x1"]) - float(c["x0"]) < float(page.width) * 0.92
        and not _bbox_intersects_any(
            (float(c["x0"]), float(c["top"]), float(c["x1"]), float(c["bottom"])),
            excluded_boxes,
        )
    ]
    if len(filtered) < 35:
        return []

    # Merge nearby curves into cohesive graphic bounding clusters
    clusters: list[list[float]] = []
    for x0, top, x1, bot in sorted(filtered, key=lambda b: (b[1], b[0])):
        merged = False
        for cl in clusters:
            if not (
                x1 < cl[0] - 24.0
                or x0 > cl[2] + 24.0
                or bot < cl[1] - 24.0
                or top > cl[3] + 24.0
            ):
                cl[0] = min(cl[0], x0)
                cl[1] = min(cl[1], top)
                cl[2] = max(cl[2], x1)
                cl[3] = max(cl[3], bot)
                merged = True
                break
        if not merged:
            clusters.append([x0, top, x1, bot])

    page_words = page.extract_words() or []
    result: list[tuple[float, float, float, float]] = []
    for cl in clusters:
        cw = cl[2] - cl[0]
        ch = cl[3] - cl[1]
        if cw < 60.0 or ch < 50.0:
            continue
        box = (
            max(0.0, cl[0] - 4.0),
            max(0.0, cl[1] - 4.0),
            min(float(page.width), cl[2] + 4.0),
            min(float(page.height), cl[3] + 4.0),
        )
        words_inside = sum(
            1
            for w in page_words
            if _bbox_intersects_any(
                (float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"])),
                [box],
                pad=0.0,
            )
        )
        # Rasterize complex vector region only when primarily artwork (very little text)
        if words_inside <= 12:
            result.append(box)
    return result


def extract_page_graphics(
    *,
    page: pdfplumber.page.Page,
    pike_page: pikepdf.Page,
    pdfium_doc: pdfium.PdfDocument,
    page_index: int,
    tables: list[ExtractedTableSpec],
    scratch_dir: Path,
    seq_start: int = 0,
) -> tuple[list[ExtractedGraphic], int]:
    """Extract images losslessly where possible, cropping transforms/diagrams via PDFium."""
    scratch_dir.mkdir(parents=True, exist_ok=True)
    page_w = float(page.width)
    page_h = float(page.height)
    page_area = max(page_w * page_h, 1.0)
    excluded = [t.bbox for t in tables]

    graphics: list[ExtractedGraphic] = []
    seq = seq_start
    pending_crops: list[tuple[tuple[float, float, float, float], float, float, bool]] = []

    for img in page.images or []:
        ix0 = max(0.0, float(img.get("x0", 0.0)))
        itop = max(0.0, float(img.get("top", 0.0)))
        ix1 = min(page_w, float(img.get("x1", 0.0)))
        ibot = min(page_h, float(img.get("bottom", 0.0)))
        w_pt = ix1 - ix0
        h_pt = ibot - itop
        if w_pt < 10.0 or h_pt < 10.0:
            continue
        # Skip full-page decorative white/background overlays
        if (w_pt * h_pt) / page_area >= 0.90:
            continue
        bbox = (ix0, itop, ix1, ibot)
        if _bbox_intersects_any(bbox, excluded):
            continue

        xobj_name = str(img.get("name", ""))
        src_w = int(img.get("srcsize", (0, 0))[0] or 0)
        src_h = int(img.get("srcsize", (0, 0))[1] or 0)

        # Preserve raw JPEG without recompression when orientation & aspect ratio align directly
        raw_jpeg_path: Path | None = None
        if xobj_name and src_w > 0 and src_h > 0:
            ratio_pdf = w_pt / max(h_pt, 1.0)
            ratio_src = src_w / max(src_h, 1.0)
            if abs(ratio_pdf - ratio_src) <= 0.08:
                raw_jpeg_path = _try_extract_lossless_jpeg(pike_page, xobj_name, scratch_dir, seq)

        if raw_jpeg_path is not None:
            graphics.append(
                ExtractedGraphic(
                    bbox=bbox,
                    image_path=raw_jpeg_path,
                    width_pt=w_pt,
                    height_pt=h_pt,
                    is_diagram_fallback=False,
                )
            )
            seq += 1
        else:
            pending_crops.append((bbox, w_pt, h_pt, False))

    existing_plus_crops = excluded + [p[0] for p in pending_crops]
    for diag_box in _detect_complex_diagram_boxes(page, excluded_boxes=existing_plus_crops):
        pending_crops.append(
            (diag_box, diag_box[2] - diag_box[0], diag_box[3] - diag_box[1], True)
        )

    existing_plus_diags = excluded + [p[0] for p in pending_crops]
    for box_diag in _detect_stacked_box_diagrams(page, excluded_boxes=existing_plus_diags):
        pending_crops.append(
            (box_diag, box_diag[2] - box_diag[0], box_diag[3] - box_diag[1], True)
        )

    if pending_crops:
        pdfium_page = pdfium_doc[page_index]
        try:
            render_dpi = 200.0
            scale = render_dpi / 72.0
            try:
                bitmap = pdfium_page.render(scale=scale, fill_color=(255, 255, 255, 255))
            except TypeError:
                bitmap = pdfium_page.render(scale=scale)
            try:
                raw_pil = bitmap.to_pil()
                if raw_pil.mode in ("RGBA", "LA") or "transparency" in raw_pil.info:
                    rgba = raw_pil.convert("RGBA")
                    white_canvas = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                    full_pil = Image.alpha_composite(white_canvas, rgba).convert("RGB")
                else:
                    full_pil = raw_pil.convert("RGB")
            finally:
                bitmap.close()
        finally:
            pdfium_page.close()

        img_w, img_h = full_pil.size
        sx = img_w / max(page_w, 1.0)
        sy = img_h / max(page_h, 1.0)

        for bbox, w_pt, h_pt, is_diag in pending_crops:
            crop_box = (
                max(0, int(bbox[0] * sx)),
                max(0, int(bbox[1] * sy)),
                min(img_w, int(bbox[2] * sx)),
                min(img_h, int(bbox[3] * sy)),
            )
            if crop_box[2] - crop_box[0] < 8 or crop_box[3] - crop_box[1] < 8:
                continue
            cropped = full_pil.crop(crop_box)
            out_path = scratch_dir / f"img_{seq:04d}.png"
            cropped.save(out_path, format="PNG", optimize=False)
            graphics.append(
                ExtractedGraphic(
                    bbox=bbox,
                    image_path=out_path,
                    width_pt=w_pt,
                    height_pt=h_pt,
                    is_diagram_fallback=is_diag,
                )
            )
            seq += 1

    graphics.sort(key=lambda g: (g.bbox[1], g.bbox[0]))
    return (graphics, seq)
