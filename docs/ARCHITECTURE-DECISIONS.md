# Architecture Decision Records (ADRs) — The Converted

**Last Updated:** 2026-12-06  

---

## ADR-001: Mobile Framework — React Native + Expo (Managed / Prebuild)
- **Status:** Accepted (Constraint)
- **Context:** Need a single-codebase iOS and Android productivity app with native file picking, sharing, encrypted storage, and smooth 60/120fps animations.
- **Decision:** Use **React Native + Expo (SDK 58 target)** with **Expo Router**, **TanStack Query**, **Zustand**, **Reanimated**, and **Gesture Handler**.
- **Alternatives Considered:** Flutter (would break TypeScript sharing with NestJS), Bare React Native CLI (higher native maintenance overhead without Expo tooling).
- **Trade-offs:** Native modules must remain aligned with Expo SDK via `npx expo install`; custom native binaries require EAS Build / prebuild rather than Expo Go alone.

## ADR-002: Backend API & Orchestration — NestJS + TypeScript
- **Status:** Accepted (Constraint)
- **Context:** Need a structured, maintainable API gateway coordinating uploads, PostgreSQL, Redis queues, Cloudinary, and WebSockets.
- **Decision:** Use **NestJS v12** with modular architecture, `@nestjs/bullmq`, `@nestjs/websockets` (`socket.io`), `@nestjs/throttler`, and `@nestjs/swagger`.
- **Alternatives Considered:** Fastify/Express standalone (less standardized DI/module boundaries), FastAPI Python-only backend (loses TypeScript DTO parity with mobile and mature BullMQ NestJS ecosystem).
- **Trade-offs:** Separates orchestration (Node.js/NestJS) from CPU-heavy document conversion (Python), adding one Redis hop in exchange for clean non-blocking API performance.

## ADR-003: Asynchronous Queue — Redis + Official Polyglot BullMQ (NestJS + Python)
- **Status:** Accepted
- **Context:** NestJS must enqueue conversion jobs that Python workers execute reliably with retries, timeouts, and cancellation.
- **Decision:** Use **Redis 7.x + BullMQ** across both runtimes (`@nestjs/bullmq` producer in NestJS; official `bullmq` Python SDK consumer in Python workers), segmented into `convert:fast`, `convert:office`, and `convert:heavy` queues.
- **Alternatives Considered:** Celery + RabbitMQ (requires Node-to-Celery custom protocol glue or AMQP), HTTP/gRPC sync calls from NestJS to Python (blocks connections, loses durable retries and backpressure).
- **Trade-offs:** Official Python `bullmq` shares identical Redis Lua scripts with Node BullMQ; requires keeping queue payload JSON contracts strictly versioned across TS and Python.

## ADR-004: Real-Time Status — Socket.IO Gateway + Adaptive HTTP Polling Fallback
- **Status:** Accepted
- **Context:** Document conversions take 1–60+ seconds; mobile clients background frequently and encounter cellular drops.
- **Decision:** Use NestJS **Socket.IO Gateway** backed by Redis Pub/Sub (`@socket.io/redis-adapter`), paired with **TanStack Query polling fallback** (`2.5s`) on disconnect and immediate `AppState` foreground reconciliation. Emit genuine processing stages only—never fake percentages.
- **Alternatives Considered:** Server-Sent Events (less reliable background/reconnect ergonomics in React Native), polling-only (higher latency and unnecessary API load).
- **Trade-offs:** Slightly higher connection state complexity on backend (solved via Redis adapter) in exchange for < 500 ms live stage feedback.

## ADR-005: Object Storage — Cloudinary (`raw` / `authenticated`) [Pending Tier Validation]
- **Status:** Proposed / Subject to Technical Validation
- **Context:** Project requires Cloudinary for temporary original and converted file storage without exposing public document URLs.
- **Decision:** Store all user documents in Cloudinary using `resource_type: "raw"` and `type: "authenticated"` with UUID-based `public_id`s, short-lived signed download URLs (`TTL ≤ 15m`), 24h automated cleanup cron, and **Console PDF/ZIP delivery restriction disabled**. Wrap behind a `StorageService` interface.
- **Alternatives Considered:** Cloudflare R2 / AWS S3 / Supabase Storage (higher raw file limits up to GBs without 10–40 MB plan caps).
- **Trade-offs:** Research verified Cloudinary caps `raw` uploads at **10 MB (Free), 20 MB (Plus), 40 MB (Advanced)**. If product requires > 40 MB uploads without Enterprise pricing, the `StorageService` abstraction allows swapping to R2/S3 cleanly.

## ADR-006: Python Processing Engine & Commercial Licensing Strategy
- **Status:** Proposed (Requires Stakeholder Sign-Off on Licensing Option)
- **Context:** Document conversion libraries span permissive licenses (`MIT`, `BSD`, `Apache-2.0`, `MPL-2.0`) and strong network-copyleft licenses (`GNU AGPL v3.0`: `PyMuPDF`, `Ghostscript`, and `pdf2docx` via its `PyMuPDF` dependency).
- **Decision:** Standardize on the **Permissive SaaS-Safe Stack** by default:
  - `pikepdf` (MPL-2.0): Split, Merge, Protect (AES-256), lossless/image-stream compression
  - `pypdfium2` (Apache-2.0/BSD): PDF-to-Image & OCR rasterization
  - `pdfplumber` (MIT) + `RapidOCR` (Apache-2.0): Table & text extraction (PDF→Excel, PDF→Word)
  - `python-docx` / `python-pptx` / `openpyxl` (MIT)
  - `img2pdf` (LGPL-3.0) + `Pillow` (HPND): Image to PDF
  - `LibreOffice` / `unoserver` (MPL-2.0): Office to PDF
- **Alternatives Considered:** Purchasing Artifex commercial licenses for `PyMuPDF` (`pdf2docx`) and `Ghostscript`.
- **Trade-offs:** Avoids AGPLv3 legal exposure and commercial licensing fees at launch; `PDF to Word` layout reconstruction via `pdfplumber` is slightly more heuristic than `pdf2docx` unless Artifex license is later acquired.

## ADR-007: Database — Supabase PostgreSQL via Supavisor Pooler
- **Status:** Accepted
- **Context:** Need reliable relational persistence for jobs, file metadata, and device ownership without managing raw Postgres ops.
- **Decision:** Use **Supabase PostgreSQL** connected via **Supavisor Transaction Mode (port `6543`)** for runtime NestJS queries and Direct port `5432` for migrations. Centralize all DB writes in NestJS (Python workers emit Redis events rather than opening direct Postgres pools).
- **Alternatives Considered:** Self-hosted Postgres, Python workers writing directly to Postgres (multiplies connection pool pressure).
- **Trade-offs:** Production requires Supabase **Pro tier** ($25/mo+) because Free tier auto-pauses after 7 days of inactivity.

## ADR-008: Anonymous Ownership — Cryptographic Device Identity + HMAC Signing
- **Status:** Accepted
- **Context:** v1.0 strictly prohibits mandatory login/signup while still protecting confidential user files and history from unauthorized access.
- **Decision:** Generate `device_id` (UUIDv4) + `device_secret` (256-bit) on first launch inside `expo-secure-store`. Register `SHA-256(device_secret)` with NestJS and sign every API/WebSocket request via **HMAC-SHA256** (`X-Device-Id`, `X-Device-Timestamp`, `X-Device-Signature`).
- **Alternatives Considered:** Plain unauthenticated `device_id` header (vulnerable to trivial UUID guessing/IDOR), invisible JWT issued once without proof-of-possession (weaker if token leaks; HMAC proves key possession per request).
- **Trade-offs:** Uninstalling the app on Android clears `device_secret` and severs access to server history—acceptable given the 24h ephemeral binary lifecycle and privacy-first positioning.

## ADR-009: Upload Strategy — Backend-Mediated Streaming Validation
- **Status:** Accepted
- **Context:** Untrusted binary files must be verified for magic bytes, extension, and size before entering storage or worker queues.
- **Decision:** Route uploads through NestJS (`POST /api/v1/uploads`), validate magic bytes + size limit synchronously on stream/temp buffer, then push to private Cloudinary.
- **Alternatives Considered:** Direct mobile-to-Cloudinary signed upload (allows attackers to upload arbitrary payloads up to Cloudinary's limit or bypass magic-byte checks before NestJS sees them).
- **Trade-offs:** Uses NestJS bandwidth/CPU briefly during upload, which is bounded by the 10–40 MB file cap and buys strict pre-storage security validation.

## ADR-010: Design Language — Monochromatic Grayscale + Single Electric Cobalt Accent
- **Status:** Accepted
- **Context:** Must achieve an award-winning minimalist productivity aesthetic across Light and Dark themes.
- **Decision:** Use neutral zinc/gray palette (`#FFFFFF`, `#F8F8F8`, `#F1F1F1`, `#A1A1AA`, `#27272A`, `#09090B`) with **`#2563EB` (Electric Cobalt)** reserved strictly for primary action buttons and active stage indicators.
- **Alternatives Considered:** Multi-color category badges (violates minimalist constraint and causes visual clutter).
- **Trade-offs:** Relies heavily on typography, spacing, and subtle 1px borders (`#E4E4E7` / `#27272A`) for hierarchy rather than color coding.
