# 07 — File Conversion Engine

**Product Name:** The Converted  
**Document Version:** 1.0.0  
**Status:** Draft for Review  
**Last Updated:** 2026-12-06  

---

## 1. Engine Architecture & Licensing Audit

The Python Processing Engine runs inside isolated Docker worker containers consuming BullMQ jobs from Redis via the official `bullmq` Python SDK.

### 1.1 Critical Licensing & Dependency Findings (Verified 2026-12-06)

> **CRITICAL COMMERCIAL ARCHITECTURE WARNING:** Several popular Python PDF libraries carry **GNU AGPL v3.0** licenses, which require open-sourcing your entire backend network service if used without purchasing a commercial license.

| Library / Binary | Version Target | License | Commercial SaaS Impact | Role / Verdict |
| :--- | :--- | :--- | :--- | :--- |
| **pypdfium2** | `4.x` | **Apache-2.0 / BSD-3-Clause** | **Safe & Free** for closed-source SaaS | **Recommended** primary PDF rasterizer (`PDF to Image`, OCR page rendering). |
| **pikepdf** (wraps `QPDF`) | `9.x` | **MPL-2.0** | **Safe & Free** (modifications to pikepdf itself must be shared; SaaS app remains proprietary) | **Recommended** for `Split PDF`, `Merge PDF`, `Protect PDF` (AES-256), repair, and object optimization. |
| **pypdf** | `5.x` | **BSD-3-Clause** | **Safe & Free** | Lightweight pure-Python PDF metadata/page-count inspection. |
| **pdfplumber** (`pdfminer.six`) | `0.11.x` | **MIT** | **Safe & Free** | **Recommended** primary PDF coordinate & table extractor (`PDF to Excel`, permissive `PDF to Word`). |
| **python-docx** | `1.1.x` | **MIT** | **Safe & Free** | **Recommended** `.docx` reader/writer (`PDF to Word`, `PowerPoint to Word`, `Word to PowerPoint`). |
| **python-pptx** | `1.0.x` | **MIT** | **Safe & Free** | **Recommended** `.pptx` reader/writer (`PDF to PPT`, `Word to PPT`, `PPT to Word`). |
| **openpyxl** | `3.1.x` | **MIT** | **Safe & Free** | **Recommended** `.xlsx` creation/styling (`PDF to Excel`). |
| **pandas** | `2.2.x` | **BSD-3-Clause** | **Safe & Free** | Tabular normalization and CSV ingestion (`Excel to PDF` CSV support, `PDF to Excel`). |
| **Pillow** | `11.x` | **HPND (MIT-like)** | **Safe & Free** | Image decoding, EXIF auto-orient, format conversion (`Image to PDF`, `PDF to Image`). |
| **img2pdf** | `0.5.x` | **LGPL-3.0** | **Safe** for SaaS via dynamic Python module usage (keep unmodified) | **Recommended** lossless embedding of JPEG/PNG into PDF (`Image to PDF`). |
| **LibreOffice Headless** (`unoserver`) | `24.x` | **MPL-2.0** | **Safe & Free** for backend SaaS | **Recommended** for `Word to PDF`, `PowerPoint to PDF`, `Excel to PDF`, and legacy `.doc`/`.ppt`/`.xls` ingestion. |
| **Poppler** (`pdftoppm` / `pdf2image`) | `24.x` | **GPL-2.0 / GPL-3.0** | SaaS server use via CLI subprocess avoids distribution trigger, but **pypdfium2** is cleaner | Fallback only; prefer `pypdfium2` (Apache-2.0/BSD). |
| **RapidOCR** (`rapidocr-onnxruntime`) | `1.4.x` | **Apache-2.0** | **Safe & Free** (CPU-optimized ONNX port of PaddleOCR) | **Recommended** OCR engine for scanned PDFs (`PDF to Word`, `PDF to Excel`). |
| **Tesseract** (`pytesseract`) | `5.x` | **Apache-2.0** | **Safe & Free** | Lighter fallback OCR for simple clean Latin scans; lower accuracy on mobile photos/tables than RapidOCR. |
| **PyMuPDF (`fitz`)** | `1.24.x` | **GNU AGPL v3.0** / Commercial | **Triggers AGPLv3** across SaaS unless commercial Artifex license is purchased | **Avoid by default** unless business buys Artifex commercial license. |
| **pdf2docx** | `0.5.x` | **MIT** *(Note: depends on PyMuPDF!)* | **Inherits PyMuPDF AGPLv3** unless Artifex license is held | **Flagged:** Either acquire Artifex license for `pdf2docx`+`PyMuPDF`, or implement permissive `pdfplumber`+`pypdfium2`+`python-docx` pipeline. |
| **Ghostscript** | `10.x` | **GNU AGPL v3.0** / Commercial | **Triggers AGPLv3** across SaaS unless commercial Artifex license is purchased | **Avoid by default** in `Compress PDF`; use `pikepdf` + `pypdfium2` + `Pillow` image recompression instead (or buy Artifex license). |

### 1.2 Shared Security & Validation Pipeline (All 14 Tools)
Before running any conversion:
1. **Sanitize & Isolate:** Create `/tmp/jobs/<jobId>/` (`0700`).
2. **Magic-Byte Verification:** Inspect file header (`%PDF-`, `PK\x03\x04` for OOXML `.docx`/`.pptx`/`.xlsx`, OLE2 `\xD0\xCF\x11\xE0` for legacy `.doc`/`.ppt`/`.xls`, JPEG/PNG/WebP/HEIF signatures).
3. **Archive Bomb Protection:** For OOXML ZIPs (`.docx`, `.pptx`, `.xlsx`), check uncompressed entry total size (`<= 250 MB` and compression ratio `<= 100:1`) before parsing.
4. **Encrypted Input Check:** Detect password-encrypted PDFs/Office files early and fail fast with `ENCRYPTED_INPUT_UNSUPPORTED` (v1.0 has no Unlock tool).
5. **External Resource Blocking:** Run LibreOffice with `--norestore --nofirststartwizard` and firewall/sandbox rules blocking outbound HTTP calls from external XML links/macros.
6. **Output Verification:** Verify output exists, `size > 0`, valid magic header, and opens cleanly in parser before upload.

---

## 2. Detailed Specification for All 14 Tools

### Tool 1: PDF to Word (`.pdf` → `.docx`)
- **Purpose:** Convert digital or scanned PDFs into editable Word (`.docx`) documents.
- **User Workflow:** Select `.pdf` → Choose OCR mode (`Auto-Detect` | `Always OCR` | `Text Only`) → Tap `Convert Now` → Download `.docx`.
- **Inputs / Outputs:** Input: `.pdf` (`application/pdf`, max 200 pages / 30 pages if OCR runs). Output: `.docx`.
- **Recommended Libraries:**
  - *Option A (Permissive Default — Recommended unless Artifex license acquired):* `pdfplumber` (MIT) + `pypdfium2` (Apache-2.0) + `RapidOCR` (Apache-2.0) + `python-docx` (MIT).
  - *Option B (High-Layout Fidelity if Artifex License Acquired):* `pdf2docx` (uses `PyMuPDF`) with `RapidOCR` fallback for scanned pages.
- **Processing Methodology:**
  1. Stage `preparing`: Inspect each page with `pdfplumber` for selectable text/characters/lines/images.
  2. Detect scanned pages (text chars < 20 and large embedded/full-page raster). If `ocrMode == 'auto'` and scanned pages > 30%, trigger OCR branch (enforce ≤ 30-page OCR cap).
  3. Stage `converting`: Reconstruct reading order (paragraphs by line spacing/font size, headings by relative font scale, detected bordered/aligned tables via `pdfplumber.extract_tables()`, and cropped embedded images) into `python-docx` elements. For scanned pages, rasterize at 250 DPI via `pypdfium2`, run `RapidOCR`, and reconstruct paragraphs sorted by Y/X bounding boxes.
  4. Stage `finalizing`: Validate `.docx` opens in `python-docx`.
- **Error Scenarios:** `ENCRYPTED_INPUT_UNSUPPORTED`, `PAGE_LIMIT_EXCEEDED`, `OCR_PAGE_LIMIT_EXCEEDED`, `CORRUPT_PDF`, `PROCESSING_TIMEOUT`.
- **Quality & Limitations (Honest Disclosure):** PDF is a fixed-layout print format, not a flowing document format. Multi-column newsletters, overlapping graphics, decorative vectors, and complex nested footnotes may shift or simplify in `.docx`. OCR accuracy depends on scan contrast, skew, and handwriting (handwriting not supported).

---

### Tool 2: Word to PDF (`.docx` / `.doc` → `.pdf`)
- **Purpose:** Convert Word documents into universally readable, print-accurate PDFs.
- **Inputs / Outputs:** Input: `.docx`, `.doc`. Output: `.pdf`.
- **Options:** None required (optional: embed fonts / PDF/A compatibility in future).
- **Recommended Libraries:** **LibreOffice Headless (`unoserver`)** (MPL-2.0) + pre-installed metric-compatible open fonts (`Liberation Sans/Serif/Mono`, `Carlito`, `Caladea`, `Noto Sans`).
- **Processing Methodology:**
  1. Stage `preparing`: Validate OOXML ZIP integrity (`.docx`) or OLE2 signature (`.doc`).
  2. Stage `converting`: Send file to isolated `unoserver` worker (`--convert-to pdf`), with isolated `UserInstallation`.
  3. Stage `finalizing`: Verify PDF opens in `pikepdf` and has `>= 1` page.
- **Limitations:** If a `.docx` uses proprietary Microsoft fonts (e.g., Calibri/Cambria) not licensed on Linux workers, metric-compatible open substitutes (`Carlito` for Calibri, `Caladea` for Cambria) prevent line-wrap drift, though minor glyph differences may occur. Complex Word macros/ActiveX controls are ignored.

---

### Tool 3: PDF to PowerPoint (`.pdf` → `.pptx`)
- **Purpose:** Convert PDF pages (typically exported slide decks or handouts) into editable PowerPoint presentations.
- **Inputs / Outputs:** Input: `.pdf` (max 100 pages). Output: `.pptx`.
- **Options:** Conversion mode (`Editable Text & Elements` [best-effort] vs `High-Fidelity Slide Images` [exact visual slides]).
- **Recommended Libraries:** `pdfplumber` + `pypdfium2` + `python-pptx` + `Pillow`.
- **Processing Methodology:**
  1. Detect page dimensions per PDF page (convert PDF points to PowerPoint EMUs: `1 pt = 12700 EMU`).
  2. In *Editable* mode: extract text blocks grouped by bounding box and font size as editable `pptx` textboxes, extract tables as native `pptx` tables, and place embedded images; if page is pure vector graphics/scan, fallback to raster background image.
  3. In *High-Fidelity Slide Images* mode: rasterize each page at 200 DPI via `pypdfium2` and insert full-bleed into each slide.
- **Limitations:** Editable mode reconstructs text boxes and simple tables cleanly for digital PDFs, but complex vector diagrams, SmartArt, and animations lost when exported to PDF cannot be reconstructed as native PowerPoint shapes.

---

### Tool 4: PowerPoint to PDF (`.pptx` / `.ppt` → `.pdf`)
- **Purpose:** Export PowerPoint slide decks into portable PDFs.
- **Inputs / Outputs:** Input: `.pptx`, `.ppt`. Output: `.pdf`.
- **Options:** Optional *Include Speaker Notes* (boolean, default `false`).
- **Recommended Libraries:** **LibreOffice Headless (`unoserver`)** (MPL-2.0).
- **Processing Methodology:** Validate presentation archive → convert via `unoserver` to PDF (applying Impress notes export filter if requested) → verify output PDF via `pikepdf`.
- **Limitations:** Slide animations/transitions and embedded audio/video are flattened to static slides; proprietary fonts fall back to `Carlito`/`Liberation`.

---

### Tool 5: Word to PowerPoint (`.docx` → `.pptx`)
- **Purpose:** Transform structured Word documents into clean presentation slide decks.
- **Inputs / Outputs:** Input: `.docx`. Output: `.pptx`.
- **Options:** Slide split rule (`By Heading 1/2` [default] vs `By Page/Section`); Minimal theme (`Light Clean` | `Dark Clean`).
- **Recommended Libraries:** `python-docx` (MIT) + `python-pptx` (MIT) + `Pillow` (HPND).
- **Processing Methodology:**
  1. Parse `.docx` paragraphs, heading styles (`Heading 1`, `Heading 2`), bullet lists, tables, and inline images sequentially.
  2. Each `Heading 1` creates a Section/Title slide or new content slide; long bullet lists (> 6 bullets or > 600 chars) automatically paginate across continuation slides so text never overflows slide bounds.
  3. Tables and images are placed cleanly onto dedicated content slides scaled to fit margins.
- **Limitations:** Word documents without heading structure split by paragraph chunking/heuristics, producing basic text slides. This is a structural transformation, not an AI slide-design generator.

---

### Tool 6: PowerPoint to Word (`.pptx` → `.docx`)
- **Purpose:** Extract slide text, bullet hierarchies, tables, images, and speaker notes from a presentation into an editable Word document.
- **Inputs / Outputs:** Input: `.pptx`. Output: `.docx`.
- **Options:** `Include Speaker Notes` (boolean, default `true`), `Include Slide Thumbnails` (boolean, default `false` — requires LibreOffice→PDF→`pypdfium2` if enabled).
- **Recommended Libraries:** `python-pptx` (MIT) + `python-docx` (MIT) + `Pillow` (HPND).
- **Processing Methodology:**
  1. Iterate slides `1..N`. Add `Slide N: <Title>` as `Heading 2`.
  2. Sort shapes top-to-bottom, left-to-right; extract paragraphs/bullets preserving indent levels, tables into `docx` tables, and embedded pictures scaled to page width.
  3. Append speaker notes beneath a muted *"Speaker Notes"* sub-block when present.
- **Limitations:** Grouped vector diagrams/SmartArt shapes may extract text out of visual order or omit graphical connectors unless thumbnail mode is enabled.

---

### Tool 7: Image to PDF (`.jpg` / `.jpeg` / `.png` / `.webp` / `.heic` → `.pdf`)
- **Purpose:** Combine 1–30 ordered images into a single clean PDF.
- **Inputs / Outputs:** Input: 1–30 images (`.jpg`, `.jpeg`, `.png`, `.webp`, `.heic`). Output: `.pdf`.
- **Options:** Page size (`Fit Image` | `A4` | `Letter`), Orientation (`Auto` | `Portrait` | `Landscape`), Margin (`None` | `Small (10mm)` | `Medium (20mm)`).
- **Recommended Libraries:** `img2pdf` (LGPL-3.0) + `Pillow` (HPND) + `pillow-heif` (Apache-2.0/LGPL — verify wheel license; HEIC decoding on iOS photos).
- **Processing Methodology:**
  1. Apply EXIF orientation (`ImageOps.exif_transpose`) so phone photos never appear rotated 90°.
  2. For `Fit Image` + JPEG/PNG without alpha: embed directly via `img2pdf.convert()` **losslessly** without re-encoding JPEG bytes.
  3. Strip/flatten PNG alpha transparency onto white background (since PDF/img2pdf requires RGB/L for alpha-free printing) and convert `WEBP`/`HEIC` to lossless PNG or high-quality JPEG buffer before `img2pdf.convert()` with explicit `layout_fun` for A4/Letter + margins.
- **Limitations:** Mixing ultra-high-res 48MP photos can produce large PDFs; client/worker caps total batch size to plan upload ceiling.

---

### Tool 8: PDF to Image (`.pdf` → `.png` / `.jpg` / `.zip`)
- **Purpose:** Render PDF pages into crisp raster images.
- **Inputs / Outputs:** Input: `.pdf` (max 100 pages). Output: `.png` or `.jpg` (if 1 page rendered), or `.zip` archive containing `page_001.png ...` (if > 1 page).
- **Options:** Format (`PNG` | `JPG`), Resolution (`Standard 150 DPI` | `High 300 DPI`), Page selection (`All` | `Range`, e.g., `1-3, 5`).
- **Recommended Libraries:** `pypdfium2` (Apache-2.0/BSD) + `Pillow` (HPND) + Python `zipfile`.
- **Processing Methodology:**
  1. Parse page range (`1..N` validated against `len(pdf)`).
  2. Render each selected page using `pypdfium2` at `scale = dpi / 72` in RGB color space.
  3. Encode to PNG (`optimize=True`) or JPEG (`quality=90`, subsampling=0). Package multi-page outputs into a `.zip` with zero path traversal (`page_001.png`).
- **Limitations:** 300 DPI rendering on large architectural/poster PDFs (e.g., A0) is clamped at a max pixel dimension (e.g., `4096px` longest edge) to prevent OOM.

---

### Tool 9: Excel to PDF (`.xlsx` / `.xls` / `.csv` → `.pdf`)
- **Purpose:** Render spreadsheets into clean, paginated PDFs suitable for sharing or printing.
- **Inputs / Outputs:** Input: `.xlsx`, `.xls`, `.csv`. Output: `.pdf`.
- **Options:** Orientation (`Auto` | `Portrait` | `Landscape`), Fit to Page (`Fit All Columns on One Page` [default `true`] | `Actual Size`), Gridlines (`Show` | `Hide`).
- **Recommended Libraries:** **LibreOffice Headless (`unoserver`)** (MPL-2.0) + `openpyxl` (MIT) / `pandas` (BSD) for pre-setting page setup XML (`fitToWidth = 1`, `fitToHeight = 0`, orientation) on `.xlsx` before passing to LibreOffice!
- **Processing Methodology:**
  1. For `.csv`, normalize delimiter/UTF-8 encoding via `pandas`/`csv` into a styled `.xlsx` with auto-adjusted column widths.
  2. For `.xlsx`, optionally inject print/page setup properties (`ws.page_setup.fitToWidth = 1`, `ws.sheet_properties.pageSetUpPr.fitToPage = True`) so wide spreadsheets don't split awkwardly across 5 horizontal pages!
  3. Convert via `unoserver` to `.pdf`.
- **Limitations:** Extremely wide spreadsheets (30+ columns) scaled onto 1 landscape page will produce very small text. Live external workbook links (`='[Other.xlsx]Sheet1'!A1`) evaluate to cached values or `#REF!`.

---

### Tool 10: PDF to Excel (`.pdf` → `.xlsx`)
- **Purpose:** Extract tabular data from PDF statements, invoices, or reports into editable Excel spreadsheets.
- **Inputs / Outputs:** Input: `.pdf` (max 100 pages; 30 pages if OCR runs). Output: `.xlsx`.
- **Options:** Output structure (`One Sheet per Table` | `Combine into Single Sheet`), OCR mode (`Auto` | `Force OCR`).
- **Recommended Libraries:** `pdfplumber` (MIT) + `openpyxl` (MIT) + `pandas` (BSD) + `pypdfium2` + `RapidOCR` (Apache-2.0).
- **Processing Methodology:**
  1. Stage `preparing`: Inspect pages via `pdfplumber`.
  2. Stage `converting`: Attempt line-based and text-stream table extraction (`page.extract_tables()` with tuned `vertical_strategy`/`horizontal_strategy`). If a page is scanned, run `pypdfium2` + `RapidOCR` and cluster text bounding boxes into rows/columns by Y/X coordinate tolerance.
  3. Clean numeric strings (strip currency commas where safe, preserve leading zeros for IDs/ZIP codes), write into formatted `.xlsx` sheets with header bolding and auto-fitted column widths via `openpyxl`.
  4. If zero tables are detected across the entire document, fail gracefully with actionable error `NO_TABLES_DETECTED` (instead of returning an empty workbook).
- **Limitations:** Borderless multi-line tables, merged header cells, rotated tables, and skewed mobile camera scans cannot guarantee 100% accurate cell alignment; manual review of financial figures is recommended.

---

### Tool 11: Split PDF (`.pdf` → `.pdf` or `.zip`)
- **Purpose:** Extract specific page subsets or burst every page into individual PDFs.
- **Inputs / Outputs:** Input: `.pdf`. Output: `.pdf` (for single range/merged extraction) or `.zip` (for split-all-pages or split-by-chunk).
- **Options:** Mode (`Extract Specific Pages` with range string e.g. `1-3, 5, 8-10` vs `Split Every Page`).
- **Recommended Libraries:** `pikepdf` (MPL-2.0).
- **Processing Methodology:** Open input PDF via `pikepdf.open()`, validate page indices (`1 <= p <= len(pdf.pages)`), create new `pikepdf.Pdf.new()` appending selected pages (preserving vector quality, fonts, annotations, and outlines cleanly), or write per-page PDFs into a `.zip`.
- **Limitations:** Interactive JavaScript actions or broken cross-document internal links referencing excluded pages are stripped cleanly.

---

### Tool 12: Merge PDF (Multiple `.pdf` → `.pdf`)
- **Purpose:** Combine 2–20 ordered PDF documents into one unified PDF.
- **Inputs / Outputs:** Input: 2–20 `.pdf` files (combined size within plan cap). Output: single `.pdf`.
- **Options:** Ordered file list (`sort_order`), optional custom output filename.
- **Recommended Libraries:** `pikepdf` (MPL-2.0).
- **Processing Methodology:** Open each input PDF in `sort_order`, check none are password-encrypted, append `src.pages` into a single `pikepdf.Pdf.new()` preserving bookmarks/outlines where compatible, save linearized (`linearize=True`).
- **Limitations:** Mixing PDFs with conflicting AcroForm field names may flatten or rename duplicate field keys; encrypted inputs must be unlocked prior to merging.

---

### Tool 13: Compress PDF (`.pdf` → `.pdf`)
- **Purpose:** Reduce PDF file size for easier sharing and upload limits.
- **Inputs / Outputs:** Input: `.pdf`. Output: `.pdf`.
- **Options:** Preset (`Low` — lossless structure/metadata cleanup; `Balanced` — downsample >150 DPI images + JPEG q=80; `Maximum` — downsample >96 DPI images + JPEG q=60).
- **Recommended Libraries:**
  - *Permissive Default:* `pikepdf` (MPL-2.0) + `Pillow` (HPND) for stream re-compression & image XObject downsampling.
  - *Optional Commercial Alternative:* `Ghostscript` (`-dPDFSETTINGS=/printer|/ebook|/screen`) **only** if Artifex commercial license is purchased.
- **Processing Methodology:**
  1. Run lossless pass (`pikepdf`: compress content streams, enable object streams `object_stream_mode=pikepdf.ObjectStreamMode.generate`, remove unreferenced objects/metadata bloat).
  2. For `Balanced` / `Maximum`, iterate embedded image XObjects: skip tiny icons (`< 64×64px`), downsample oversized RGB/CMYK images proportionally using `Pillow` (`Image.Resampling.LANCZOS`), re-encode as optimized JPEG/Flate stream, and replace image stream in-place only if compressed bytes < original bytes.
  3. **Safety Check:** If output size ≥ original input size (already maximally compressed text-only PDF), return the smaller original or report `ALREADY_OPTIMIZED` cleanly with exact byte metrics.
- **Limitations:** Pure text/vector PDFs already compressed with FlateDecode shrink only minimally (5–15%); photo-heavy scanned PDFs see 50–85% reductions. `Maximum` preset introduces visible JPEG compression artifacts on fine text inside scans.

---

### Tool 14: Protect PDF (`.pdf` → `.pdf`)
- **Purpose:** Lock a PDF with strong password encryption and optional permission restrictions.
- **Inputs / Outputs:** Input: `.pdf`. Output: encrypted `.pdf`.
- **Options:** `userPassword` (required, 6–64 UTF-8 chars to open document), `ownerPassword` (optional, defaults to secure random if omitted), `allowPrinting` (boolean, default `true`), `allowCopying` (boolean, default `false`).
- **Recommended Libraries:** `pikepdf` (MPL-2.0 / QPDF AES-256).
- **Processing Methodology:**
  1. Decrypt ephemeral password payload in memory (never log!).
  2. Open PDF with `pikepdf` (fail if already encrypted).
  3. Save with `pikepdf.Encryption(user=userPassword, owner=ownerPassword, R=6, allow=pikepdf.Permissions(print_highres=allowPrinting, extract=allowCopying, modify_assembly=False, modify_annotation=False))` (`R=6` enforces **AES-256** PDF 2.0 standard!).
  4. Verify output requires the password to open (`pikepdf.open()` without password raises `pikepdf.PasswordError`, with password succeeds).
- **Security Guarantee:** Zero password persistence in DB, Redis history, filenames, or logs.

---

## 3. System Dependencies (Worker Docker Image)

- `python:3.11-slim-bookworm`
- `libreoffice-core`, `libreoffice-writer`, `libreoffice-calc`, `libreoffice-impress`, `python3-uno`, `unoserver`
- `fonts-liberation`, `fonts-crosextra-carlito`, `fonts-crosextra-caladea`, `fonts-noto-core` (prevents layout drift on Office→PDF)
- `libqpdf-dev` (required by `pikepdf` wheels or bundled in manylinux wheel)
- `libgomp1` (required by `onnxruntime` for `RapidOCR`)
- Pre-cached `RapidOCR` ONNX model weights baked into the Docker image at build time so workers never download models from GitHub/HuggingFace at runtime!
