# Convera Backend — Benchmark & Security Hardening Report

**Report Date:** 2026-12-06  
**Scope:** Phase 8 Verification (`nest-backend` + `python-engine` v0.4.0)  

---

## 1. Observed Local Docker Benchmarks (All 14 Tools)

Executed via [benchmark_engine.py](file:///D:/Convera-backend/scripts/benchmark_engine.py) inside `convera-python-engine:phase8` (`debian:bookworm-slim`, Python 3.11.2, Docker Desktop Linux container) on small representative synthetic fixtures (< 1 MB).

> **Important Distinction:** These numbers are **observed local container benchmarks on small synthetic fixtures**, NOT production SLAs for large 10–40 MB multi-page documents.

| Tool | Latency (ms) | Output Size (bytes) | Peak Process RSS (MB) | Notes |
| :--- | :---: | :---: | :---: | :--- |
| `split-pdf` | 0.9 | 717 | 192.6 | 3-page PDF range `1-2` |
| `merge-pdf` | 1.1 | 2,054 | 192.6 | 2 × 3-page PDFs |
| `protect-pdf` | 15.9 | 1,671 | 192.6 | AES-256 (`R=6`) |
| `compress-pdf` | 59.9 | 6,644 | 196.5 | Image PDF (`balanced` preset) |
| `image-to-pdf` | 22.6 | 6,677 | 196.5 | 1200×900 PNG → A4 PDF |
| `pdf-to-image` | 76.7 | 8,832 | 206.3 | 150 DPI PNG render |
| `word-to-pdf` | 1,701.7 | 15,413 | 206.3 | Cold `libreoffice --headless` subprocess |
| `ppt-to-pdf` | 1,917.1 | 12,152 | 206.3 | Cold `libreoffice --headless` subprocess |
| `excel-to-pdf` | 2,581.6 | 7,331 | 206.3 | `openpyxl` setup + LibreOffice subprocess |
| `word-to-ppt` | 42.4 | 29,693 | 206.3 | `python-docx` + `python-pptx` |
| `ppt-to-word` | 57.0 | 36,660 | 206.3 | `python-pptx` + `python-docx` |
| `pdf-to-ppt` | 53.9 | 28,453 | 206.3 | `editable` mode (`pdfplumber`) |
| `pdf-to-word` (Digital) | 43.9 | 36,666 | 206.3 | `ocrMode="off"` |
| `pdf-to-word (OCR)` | 3,522.9 | 36,600 | 686.8 | First-call `RapidOCR` ONNX model load + inference |
| `pdf-to-excel` | 24.0 | 5,009 | 686.8 | `per_table` extraction (`pdfplumber` + `openpyxl`) |

### Key Observations
- Peak process RSS including loaded `RapidOCR` ONNX models reached **686.8 MB**—comfortably under the `1,600 MB` container memory limit (`mem_limit: 1600m`) and `1.5 GB` NFR target (`NFR-PERF-007`).
- LibreOffice cold subprocess invocations take ~1.7–2.6s; scaling `worker-office` concurrency or adding persistent `unoserver` daemons can reduce startup overhead when needed.

---

## 2. Security & Hardening Verification

| Control | Verification Method | Result |
| :--- | :--- | :--- |
| **Non-Root Containers** | `docker inspect --format "{{.Config.User}}"` | `convera-nest-backend:phase8` = `node`; `convera-python-engine:phase8` = `convera` (UID 10001) |
| **Production npm Vulnerabilities** | `npm --prefix ./nest-backend audit --omit=dev` | **0 vulnerabilities found** |
| **Secret & `.env` Hygiene** | `git status --short` + code inspection | Zero `.env` files created/tracked; production env validation fails fast without required keys |
| **Anonymous Device HMAC Auth** | Vitest unit + e2e tests | `HMAC-SHA256` with `±300s` skew window, constant-time `timingSafeEqual`, `409 DEVICE_CONFLICT` hijack guard |
| **Upload & Input Validation** | `magic-bytes.util.spec.ts` + `test_sandbox_and_validators.py` | Binary magic-byte checks, OOXML directory check (`word/`/`ppt/`/`xl/`), ZIP-bomb ratio & path-traversal rejection, encrypted PDF guard |
| **Transient Password Security (`Protect PDF`)** | `job-options.validator.spec.ts`, `test_crypto.py`, `cross-runtime-worker.e2e-spec.ts` | Stripped from `sanitizedOptions`, encrypted via AES-256-GCM in BullMQ payload, masked (`[REDACTED]`) in logs |
| **Cross-Runtime Encryption & Relay** | `test/cross-runtime-worker.e2e-spec.ts` | Real `protect-pdf` job executed across NestJS → Redis → Python Docker → Socket.IO; output PDF unlocked with user password |
| **Per-Job Sandbox Cleanup** | `test_worker_lifecycle.py` & `test_sandbox_and_validators.py` | `/tmp/convera-jobs/<jobId>` deleted cleanly on success, cancellation, timeout, and exceptions |

---

## 3. Remaining Pre-Production Operations Tasks (Outside Local Scope)

1. Provision production **Supabase PostgreSQL** (Pro+ tier), run `nest-backend/migrations/001_initial_schema.sql` on port `5432`, and connect runtime via Supavisor port `6543`.
2. Provision production **Cloudinary** environment, disable *"Restrict PDF and ZIP files delivery"* in Console → Security, and align `MAX_FILE_SIZE_BYTES` with the active Cloudinary plan cap (10 MB Free / 20 MB Plus / 40 MB Advanced).
3. Provision TLS-enabled managed **Redis 7.x** and configure GitHub Actions / container registry secrets.
