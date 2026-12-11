# 01 — Product Requirements Document (PRD)

**Product Name:** The Converted  
**Associated Web Properties:** `https://theconverted.com` *(Note: `https://easyfileconvertor.com` also appeared in planning inputs; see [Unresolved Questions](#15-unresolved-questions))*  
**Document Version:** 1.0.0  
**Status:** Draft for Review  
**Last Updated:** 2026-12-06  

---

## 1. Product Overview

**The Converted** is a cross-platform (iOS and Android) mobile productivity application that brings fast, reliable, privacy-focused file conversion and PDF document utilities into a single minimalist workspace. Built under the same product identity as `theconverted.com`, the mobile app eliminates the friction, ad clutter, dark patterns, and forced sign-ups common across consumer file-conversion tools.

Users select a tool, pick a document or image from their device, configure optional parameters, monitor real-time server-side processing stages, and immediately download or share the converted file—without creating an account or paying for basic access in v1.0.

---

## 2. Product Vision & Core Principles

### Vision Statement
> **"Everything You Need. One Place."**  
> Make document conversion and file management simple, fast, and accessible to everyone through an exceptionally refined mobile experience.

### Core Principles
1. **Premium User Experience:** Crafted with the restraint, responsiveness, and typographic clarity of top-tier productivity software (inspired by Linear, Notion, Things 3, Raycast, and Apple productivity apps).
2. **Minimalist Interface:** Monochromatic grayscale UI with a single purposeful accent color reserved strictly for primary actions.
3. **Fast File Uploading & Processing:** Direct-to-storage or chunked/streamed uploads paired with dedicated asynchronous Python workers.
4. **Reliable Conversion Quality:** Best-in-class open-source engines per format pair, paired with honest user expectations when layout reconstruction or OCR is required.
5. **Real-Time Processing Updates:** Genuine WebSocket stage updates (`Uploading` → `Validating` → `Queued` → `Processing` → `Completed`)—never fabricated progress bars.
6. **Simple Navigation:** Consistent 3-tab shell (`Home`, `Tools`, `History`) plus `Settings` and a uniform 8-step Tool Detail flow.
7. **Secure Document Handling:** Private authenticated storage, short-lived signed downloads, cryptographic device ownership, and automatic temporary file deletion.
8. **Scalable Architecture:** Stateless NestJS API + Redis/BullMQ queue + horizontally scalable Python worker pool.
9. **No Unnecessary Complexity:** Zero mandatory login, zero paywalls, zero bloat in v1.0.
10. **Modular Architecture for Future Tools:** Registry-driven tool definitions on backend and mobile so new formats plug in cleanly.

---

## 3. Problem Statement

Mobile users frequently receive PDFs, Word documents, PowerPoint decks, Excel spreadsheets, and multi-page scans via email, messaging apps, or cloud drives, and need to convert, combine, shrink, or lock them on the go. Existing mobile solutions suffer from at least one major flaw:

1. **Fragmented Single-Purpose Apps:** Users install separate apps to merge PDFs, convert images to PDF, or extract Word text.
2. **Aggressive Monetization & Forced Registration:** Many apps allow selecting a file only to trap the user behind a paywall or mandatory signup before downloading.
3. **Cluttered, Untrustworthy UX:** Ad-heavy interfaces, fake progress spinners, and unclear file privacy policies deter users handling contracts, invoices, or academic records.
4. **Poor Conversion Fidelity Without Transparency:** Tools claim "100% lossless conversion" for complex PDF-to-Word or PDF-to-Excel tasks and fail silently or output garbled layouts.

---

## 4. Target Audience & User Personas

| Persona | Role / Context | Primary Needs | Pain Points |
| :--- | :--- | :--- | :--- |
| **Amina, Operations Consultant** | Works remotely from tablet & phone; receives client PDFs, DOCX proposals, and XLSX budgets. | Convert DOCX/PPTX/XLSX to PDF before sending; merge signed pages; password-protect sensitive PDFs. | Doesn't want to open a laptop just to merge or lock a PDF; needs strict privacy. |
| **Daniel, University Student** | Scans lecture handouts and submits assignments via mobile LMS. | Combine camera/gallery photos into one clean PDF (`Image to PDF`), compress large PDFs under portal upload caps (`Compress PDF`), extract editable notes (`PDF to Word`). | Upload size limits on university portals; bloated apps with watermarks. |
| **Sofia, Freelance Designer / PM** | Reviews pitch decks and client assets on the move. | Convert PDF decks to PowerPoint (`PDF to PPTX`), extract slides as high-res PNGs (`PDF to Image`), split multi-section PDFs (`Split PDF`). | Desktop-only workflows; clunky mobile file browsers. |
| **Tariq, Small Business Owner** | Manages invoices, receipts, and tabular statements on mobile. | Convert financial PDFs to Excel (`PDF to Excel`) and Excel quotes to PDF (`Excel to PDF`). | Messy tables when copy-pasting from PDFs; complex spreadsheet apps. |

---

## 5. Product & Business Goals

### Product Goals
- **PG-1:** Deliver all 14 core conversion and PDF management tools in a unified, consistent mobile workflow in v1.0.
- **PG-2:** Achieve zero-friction onboarding: go from app install to starting first conversion in ≤ 3 taps without signup.
- **PG-3:** Provide accurate, honest, real-time job lifecycle visibility over WebSockets with graceful polling fallback.
- **PG-4:** Enforce privacy-by-design with private asset storage, zero permanent public document URLs, and 24-hour automatic asset purge.

### Business Goals
- **BG-1:** Extend `theconverted.com` brand equity into iOS and Android app stores with a flagship productivity experience.
- **BG-2:** Build an active anonymous user base and establish high retention/repeat tool usage before introducing optional cloud accounts or Pro tiers in future phases.
- **BG-3:** Maintain predictable unit economics per conversion by enforcing file size/page caps, aggressive storage lifecycle cleanup, and efficient worker concurrency.

---

## 6. Initial Product Scope — 14 Core Tools

All 14 tools are **MVP (Must-Have)** for v1.0, grouped into 4 categories:

### A. Document Conversion (6 Tools)
1. **PDF to Word (`.pdf` → `.docx`)** — Reconstruct editable Word documents from digital or scanned PDFs.
2. **Word to PDF (`.docx` / `.doc` → `.pdf`)** — Render Word documents to portable, layout-preserved PDFs.
3. **PDF to PowerPoint (`.pdf` → `.pptx`)** — Convert PDF pages into editable/slide-based PowerPoint presentations.
4. **PowerPoint to PDF (`.pptx` / `.ppt` → `.pdf`)** — Export presentations to universally readable PDFs.
5. **Word to PowerPoint (`.docx` → `.pptx`)** — Transform structured Word documents (headings/sections/tables) into slide decks.
6. **PowerPoint to Word (`.pptx` → `.docx`)** — Extract slide titles, body text, speaker notes, and tables into structured Word documents.

### B. Image Conversion (2 Tools)
7. **Image to PDF (`.jpg` / `.jpeg` / `.png` / `.webp` / `.heic` → `.pdf`)** — Combine one or multiple ordered images into a single PDF with page size/margin/orientation controls.
8. **PDF to Image (`.pdf` → `.png` / `.jpg` or `.zip`)** — Render PDF pages into raster images (single image or ZIP archive for multi-page selection).

### C. Spreadsheet Conversion (2 Tools)
9. **Excel to PDF (`.xlsx` / `.xls` / `.csv` → `.pdf`)** — Render spreadsheets into paginated, print-ready PDFs.
10. **PDF to Excel (`.pdf` → `.xlsx`)** — Detect and extract tabular data from PDFs into structured Excel workbooks.

### D. PDF Management (4 Tools)
11. **Split PDF (`.pdf` → `.pdf` or `.zip`)** — Extract specific page ranges or split every page into separate PDF files.
12. **Merge PDF (multiple `.pdf` → single `.pdf`)** — Combine 2 or more ordered PDFs into one document.
13. **Compress PDF (`.pdf` → `.pdf`)** — Reduce PDF file size using selectable compression presets (`Low`, `Balanced`, `Maximum`).
14. **Protect PDF (`.pdf` → `.pdf`)** — Encrypt a PDF with user/owner passwords using AES-256 encryption.

> Detailed technical specifications, library trade-offs, and conversion quality limitations for all 14 tools are defined in [07-FILE-CONVERSION-ENGINE.md](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/docs/07-FILE-CONVERSION-ENGINE.md) and summarized in [TOOL-CAPABILITY-MATRIX.md](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/TOOL-CAPABILITY-MATRIX.md).

---

## 7. Feature Prioritization (MoSCoW)

| Priority | Feature / Capability | Release Target |
| :--- | :--- | :--- |
| **Must Have** | Welcome screen (`Get Started` → Home, no login) | v1.0 (MVP) |
| **Must Have** | Home, Tools, History, Settings, and Tool Detail screens | v1.0 (MVP) |
| **Must Have** | All 14 conversion & PDF management tools | v1.0 (MVP) |
| **Must Have** | Anonymous device identity (`device_id` + `device_secret`) & secure job ownership | v1.0 (MVP) |
| **Must Have** | Real-time WebSocket processing stage updates + HTTP polling fallback | v1.0 (MVP) |
| **Must Have** | Light / Dark / System theme support | v1.0 (MVP) |
| **Must Have** | Local file download, native OS Share Sheet, and cache clearing | v1.0 (MVP) |
| **Must Have** | 24-hour automatic temporary file deletion & rate limiting | v1.0 (MVP) |
| **Should Have** | Home screen search bar (client-side instant filter across 14 tools & recent jobs) | v1.0 (MVP) |
| **Should Have** | Frequently used tools strip derived from local usage counters | v1.0 (MVP) |
| **Should Have** | Job cancellation (`Queued` / early `Processing`) and one-tap Retry on failed jobs | v1.0 (MVP) |
| **Could Have** | Batch multi-file conversion queue (converting N files into N independent outputs) | v1.1+ |
| **Won't Have (v1.0)** | User accounts, login/signup, cloud sync across devices | Future (v2.0+) |
| **Won't Have (v1.0)** | Paid subscriptions, credits, or in-app purchases | Future (v2.0+) |
| **Won't Have (v1.0)** | In-app PDF editor, e-signatures, OCR-only standalone text extractor, audio/video conversion | Future (v2.0+) |

---

## 8. Core User Journeys

### Journey 1: First-Time Launch to First Conversion
1. User opens **The Converted** for the first time.
2. App displays the **Welcome Screen**: *"Everything You Need. One Place."* and primary CTA **`Get Started`**.
3. App silently initializes an anonymous cryptographic device identity (`device_id` + `device_secret` stored in secure device storage) if not already present.
4. User taps **`Get Started`** → lands directly on **Home Screen** (no signup wall).
5. User taps a Featured Tool (e.g., **Word to PDF**), selects a `.docx` file via the OS document picker, reviews file metadata (name, size, extension), and taps **`Convert Now`**.
6. App uploads file, creates conversion job, and transitions to **Processing Screen** showing live stages (`Uploading` → `Validating` → `Queued` → `Converting` → `Uploading result` → `Completed`).
7. On **Success Screen**, user taps **`Download`** (saves to local app documents / OS downloads) or **`Share`** (opens iOS/Android Share Sheet).

### Journey 2: Multi-File Workflow (Merge PDF / Image to PDF)
1. User opens **Merge PDF** or **Image to PDF**.
2. User selects 2–20 files (via Document Picker or Image Picker).
3. Selected file list allows **drag-to-reorder**, individual item removal, and adding more files.
4. User configures optional output filename (or accepts auto-generated name) and taps **`Merge PDFs`** / **`Create PDF`**.
5. Real-time processing proceeds → Success Screen → Download/Share.

### Journey 3: History Re-Download & Retry
1. User navigates to the **History** tab.
2. User sees past conversions ordered newest-first, showing original filename, conversion type, timestamp, status (`Completed`, `Failed`, `Processing`, `Expired`), and output filename.
3. For a `Completed` job within the 24-hour retention window (or already downloaded locally), user taps **`Download`** or **`Share`**.
4. For an expired server asset that was previously downloaded locally, user can still **`Share`** the local cached file; if deleted from both local cache and server, status shows `Expired` clearly.
5. For a `Failed` job where the input asset is still valid, user taps **`Retry`** to re-enqueue without re-picking the file.

---

## 9. Application Navigation Architecture

```mermaid
flowchart TD
    Launch["App Launch"] --> FirstRun{"Has completed onboarding?"}
    FirstRun -- No --> Welcome["Welcome Screen (No Auth)"]
    FirstRun -- Yes --> Tabs["Main Tab Navigator"]
    Welcome -- "Tap 'Get Started'" --> Tabs

    Tabs --> Home["Home Tab"]
    Tabs --> Tools["Tools Tab (All 14 Tools)"]
    Tabs --> History["History Tab"]
    Tabs --> Settings["Settings Tab (or Header Action -> Settings)"]

    Home -- "Tap Tool Card / Search Result" --> ToolDetail["Tool Detail Screen"]
    Tools -- "Tap Tool Card" --> ToolDetail
    Home -- "Tap Recent File" --> HistoryDetail["Job / Result Detail"]
    History -- "Tap Job Row" --> HistoryDetail

    ToolDetail -- "Tap Primary CTA" --> Processing["Processing Screen (Live Stage)"]
    Processing -- "Completed" --> Success["Success / Result Screen"]
    Processing -- "Failed" --> ErrorState["Error Screen + Retry"]
```

> **Navigation Decision:** Use a clean 4-tab bottom bar (`Home`, `Tools`, `History`, `Settings`) so every primary destination—including `Settings`—is reachable in 1 tap with zero hidden drawers or hamburger menus. See [03-UI-UX-DESIGN-SYSTEM.md](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/docs/03-UI-UX-DESIGN-SYSTEM.md) for tab bar specifications.

---

## 10. MVP Scope vs. Out-of-Scope

### In Scope (v1.0 MVP)
- iOS (15.0+) and Android (API 26 / Android 8.0+) mobile app built with React Native + Expo.
- 14 specified tools with uniform UI and per-tool options.
- Anonymous device-bound job ownership and history.
- NestJS API + BullMQ + Redis + Python worker processing pipeline.
- Supabase PostgreSQL persistence + Cloudinary private storage (subject to file-size/tier validation).
- Real-time Socket.IO job progress updates + HTTP polling fallback.
- Light, Dark, and System themes.
- Local storage cache management, Privacy Policy, Terms of Service, About, and Support links.

### Explicitly Out of Scope (v1.0)
- User authentication, OAuth, magic links, or profile management.
- Subscriptions, Stripe/App Store/Play Store billing, paywalls, or usage quotas tied to paid tiers.
- Web app implementation (`theconverted.com` is an existing separate property).
- Offline on-device conversion (all conversions run on backend Python workers in v1.0).
- Collaborative editing, cloud drive two-way sync (Google Drive/Dropbox OAuth integrations), or annotation tools.
- Batch zip conversion of mixed unrelated tools in a single job.

---

## 11. Future Expansion Roadmap (Post-v1.0)

1. **v1.1 — Quality & Productivity Polish:** Batch queue (convert multiple files sequentially/in parallel), page thumbnail preview before Split/Merge, custom OCR language packs.
2. **v1.2 — Expanded Formats:** Markdown ↔ PDF/DOCX, HTML to PDF, SVG/TIFF/BMP conversions, Unlock PDF (remove known password), Rotate/Reorder PDF pages.
3. **v2.0 — Optional Accounts & Pro Tier:** Optional user accounts for cross-device history sync, extended retention (30 days), larger file size caps (e.g., 250 MB+), and higher concurrency tiers.

---

## 12. Product Success Metrics (KPIs)

| Metric | Target (First 90 Days Post-Launch) | Measurement Method |
| :--- | :--- | :--- |
| **Onboarding Completion Rate** | ≥ 92% of installs tap `Get Started` and reach Home | Anonymous client telemetry (opt-out respected) / funnel events |
| **Time to First Conversion Start** | Median ≤ 45 seconds from `Get Started` | Client timestamp delta |
| **Conversion Job Success Rate** | ≥ 97.5% for valid, non-corrupted inputs | Backend job status ratio (`completed / (completed + failed_internal)`) |
| **Upload-to-Completion Latency** | Median ≤ 12 seconds for standard files (< 5 MB) | Backend job lifecycle timestamps (target, to be benchmarked) |
| **Repeat Usage (7-Day Retention)** | ≥ 25% of devices run ≥ 2 conversions across separate days | Anonymous `device_id` cohort aggregation |
| **Crash-Free Sessions** | ≥ 99.5% on iOS and Android | Sentry / crash reporting |

---

## 13. Assumptions & Constraints

### Assumptions
- Users have active internet connectivity during upload, conversion monitoring, and initial download (local cached outputs remain viewable/shareable offline).
- Users accept a 24-hour server retention window for temporary input and output files in exchange for privacy and free anonymous access.
- Complex PDF-to-Word and PDF-to-Excel conversions prioritize editable structure and readability rather than 100% pixel-identical desktop publishing fidelity.

### Constraints
- **No Auth / No Payments:** Strictly enforced for v1.0.
- **Selected Stack:** React Native + Expo, NestJS + TypeScript, Supabase PostgreSQL, Cloudinary (validated against size/plan limits), Python engine, Redis + BullMQ, WebSockets.
- **Cloudinary Free/Standard Raw Size Limits:** Cloudinary enforces 10 MB (Free), 20 MB (Plus), and 40 MB (Advanced) limits on `raw` assets. MVP max upload size must align with the provisioned Cloudinary plan (see [ADR-005](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/ARCHITECTURE-DECISIONS.md)).
- **Open-Source Licensing:** Commercial SaaS deployment must avoid AGPLv3 contamination (`PyMuPDF`, `Ghostscript`) unless commercial licenses are acquired from Artifex.

---

## 14. Risks & Mitigations

| Risk | Likelihood | Impact | Mitigation |
| :--- | :--- | :--- | :--- |
| **Cloudinary `raw` file size cap & PDF delivery block** | High | High | Verify Cloudinary plan limits early; disable "Restrict PDF and ZIP delivery" in Console; keep S3/R2 storage adapter abstraction ready if > 40 MB files are required. |
| **AGPLv3 license trigger (`PyMuPDF` / `pdf2docx` / `Ghostscript`)** | High | High | Default to permissive stack (`pypdfium2` + `pikepdf` + `pdfplumber` + `LibreOffice` + `RapidOCR` + `img2pdf`) OR obtain Artifex commercial license prior to commercial launch. |
| **Abuse by automated bots (anonymous API)** | Medium | High | Require HMAC-signed device requests, strict IP + `device_id` rate limiting, file magic-byte validation, and per-job CPU/memory/timeout limits. |
| **User frustration with PDF→Word / PDF→Excel formatting shifts** | Medium | Medium | Set clear expectations in Tool Detail UI ("Best for text & standard tables; complex layouts may shift") and support OCR mode toggle for scanned PDFs. |
| **LibreOffice concurrency lock/hangs** | High | Medium | Isolate each conversion with unique `-env:UserInstallation` or containerize `unoserver` worker pools with hard process timeouts and reaper watchdogs. |

---

## 15. Unresolved Questions

1. **Canonical Domain Confirmation:** Confirm whether the primary brand domain for legal links, support email, and deep links is `https://theconverted.com` or `https://easyfileconvertor.com` (both appeared in initial project briefs).
2. **Maximum Supported File Size for v1.0:** Will v1.0 launch on Cloudinary Free (10 MB cap), Plus (20 MB), Advanced (40 MB), or an alternative object store for larger files (e.g., 50–100 MB)?
3. **Licensing Strategy for `pdf2docx` / `PyMuPDF` / `Ghostscript`:** Will the business purchase an Artifex commercial license for PyMuPDF/Ghostscript, or commit strictly to the permissive Python stack (`pypdfium2` + `pdfplumber` + `pikepdf` + `LibreOffice`)?
4. **Telemetry & Crash Reporting Consent:** Confirm whether anonymous usage analytics (screen views, tool popularity) will be included in v1.0 and whether an in-app telemetry opt-out toggle is required on the Settings screen.
