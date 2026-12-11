# 02 — Software Requirements Specification (SRS)

**Product Name:** The Converted  
**Document Version:** 1.0.0  
**Status:** Draft for Review  
**Last Updated:** 2026-12-06  

---

## 1. Purpose & Requirement Conventions

This document defines unambiguous, testable functional and non-functional requirements across the Mobile Client (`MOB`), Backend API & Orchestration (`API`), Python Processing Engine (`PROC`), Real-Time & Queueing (`RT`), Data & Storage (`DATA`), Security (`SEC`), Performance (`PERF`), and Accessibility (`ACC`).

### Requirement ID Format
`<CATEGORY>-<DOMAIN>-<NNN>`
- `FR-*`: Functional Requirement
- `NFR-*`: Non-Functional Requirement

### Priority Levels
- **P0 (Critical):** Mandatory for v1.0 MVP release.
- **P1 (High):** Strongly expected for v1.0 launch polish.
- **P2 (Medium):** Included if schedule permits; otherwise deferred cleanly.

---

## 2. Functional Requirements

### 2.1 Mobile Application (`FR-MOB`)

| ID | Requirement | Priority | Acceptance Criteria |
| :--- | :--- | :--- | :--- |
| **FR-MOB-001** | On first launch, the app shall display the Welcome Screen with headline *"Everything You Need. One Place."* and primary CTA **`Get Started`**, without any login or signup prompt. | P0 | Fresh install displays Welcome Screen; tapping `Get Started` navigates to Home tab and persists `hasCompletedOnboarding = true`. Subsequent launches open directly to Home tab. |
| **FR-MOB-002** | The app shall initialize and persist a unique anonymous `device_id` (UUIDv4) and `device_secret` (256-bit random token) inside OS-encrypted secure storage (`expo-secure-store`). | P0 | Both credentials persist across app restarts and are never logged or stored in plaintext AsyncStorage. |
| **FR-MOB-003** | The Home Screen shall display a welcome header, tool/recent search bar, Featured Tools section, Frequently Used Tools section (hidden or seeded sensibly if no history), all 4 tool categories, and Recent Files list. | P0 | All sections render in grayscale palette; tapping any tool opens its Tool Detail Screen; typing in search filters tools in < 100 ms. |
| **FR-MOB-004** | The Tools Screen shall list all 14 v1.0 tools grouped under 4 categories: Document Conversion (6), Image Conversion (2), Spreadsheet Conversion (2), and PDF Management (4). | P0 | Exactly 14 tools are accessible and categorized accurately; tapping any card navigates to `/tools/[toolId]`. |
| **FR-MOB-005** | Every Tool Detail Screen shall follow the uniform 8-step workflow: (1) tool intro, (2) file selection, (3) selected file metadata, (4) tool options, (5) primary action CTA, (6) live processing view, (7) success view, (8) download/share actions. | P0 | All 14 tools implement the shared workflow shell; multi-file tools (`Merge PDF`, `Image to PDF`) support adding, removing, and drag-reordering inputs. |
| **FR-MOB-006** | File selection shall validate MIME type, file extension, and maximum file size client-side before starting upload, displaying clear inline error feedback if invalid. | P0 | Selecting an unsupported extension or oversized file blocks upload and shows a human-readable error message with the exact limit. |
| **FR-MOB-007** | During active processing, the Processing Screen shall display actual server-reported processing stages (`Uploading`, `Validating`, `Queued`, `Preparing`, `Processing`, `Converting`, `Compressing`, `Finalizing`, `Uploading result`, `Completed`, `Failed`) and allow cancelling queued jobs. | P0 | Stage label updates as WebSocket/polling events arrive; no simulated/fake timer-based progress percentage is displayed. |
| **FR-MOB-008** | On job completion, the user shall be able to download the output file to device storage (App Documents / Downloads) and invoke the native OS Share Sheet (`expo-sharing`). | P0 | Downloaded file opens cleanly in native viewers; Share Sheet presents compatible apps. |
| **FR-MOB-009** | The History Screen shall display past conversion jobs for the current device (original filename, conversion type, timestamp, status, output filename) with Download, Share, Delete, and Retry (for eligible failed jobs) actions. | P0 | History works without an account; local metadata survives offline launch; active/completed server assets within 24h remain downloadable. |
| **FR-MOB-010** | The Settings Screen shall provide Light/Dark/System theme switching, local cache size inspection and "Clear Cache" action, Privacy Policy, Terms of Service, About (app version/website), and Support contact. | P0 | Changing theme updates UI immediately and persists across restarts; Clear Cache removes temporary downloaded files and updates displayed storage size to `0 MB`. |

### 2.2 Backend API & Orchestration (`FR-API`)

| ID | Requirement | Priority | Acceptance Criteria |
| :--- | :--- | :--- | :--- |
| **FR-API-001** | The NestJS API shall expose versioned REST endpoints under `/api/v1/` and generate OpenAPI 3.x documentation via `@nestjs/swagger`. | P0 | All endpoints follow `/api/v1/...`; Swagger JSON/UI is valid in non-production environments. |
| **FR-API-002** | The API shall support anonymous device registration (`POST /api/v1/devices/register`) storing `device_id` and `SHA-256(device_secret)` in Supabase PostgreSQL. | P0 | Returning 201/200 binds device identity; `device_secret` plaintext is never persisted in DB or logs. |
| **FR-API-003** | Every protected job, upload, and download endpoint shall verify device ownership using signed request headers (`X-Device-Id`, `X-Device-Timestamp`, `X-Device-Signature`). | P0 | Requests with missing, expired (> 5 min skew), or invalid HMAC signatures return `401 Unauthorized`; accessing another device's `jobId` returns `403 Forbidden`. |
| **FR-API-004** | The API shall coordinate file uploads either via backend-mediated multipart upload (with streaming size/magic-byte check) or short-lived signed Cloudinary upload parameters followed by server-side asset verification. | P0 | Unverified or tampered files cannot be queued; file extension, magic bytes, and size limits are enforced server-side before job creation. |
| **FR-API-005** | `POST /api/v1/jobs` shall validate tool ID, input file ownership, and tool-specific options via Zod/class-validator DTOs, persist a `conversion_jobs` row, and enqueue a BullMQ job in Redis. | P0 | Invalid parameters return `400 Bad Request` with structured field errors; valid requests return `202 Accepted` with `jobId` and initial status `queued`. |
| **FR-API-006** | The API shall prevent duplicate identical job submissions within a short idempotency window using an `Idempotency-Key` header. | P1 | Repeating the exact same `POST /api/v1/jobs` with the same `Idempotency-Key` within 10 minutes returns the existing `jobId` instead of creating duplicate work. |
| **FR-API-007** | `POST /api/v1/jobs/:id/cancel` shall cancel a job in `queued` state immediately and signal cancellation to active workers where supported. | P1 | Queued job is removed from BullMQ, DB status transitions to `cancelled`, and WebSocket emits `job:cancelled`. |
| **FR-API-008** | `POST /api/v1/jobs/:id/retry` shall re-enqueue a `failed` job if its original input files in Cloudinary have not expired. | P1 | Failed job with valid input asset creates/re-queues execution; expired input returns `410 Gone` (`INPUT_EXPIRED`). |
| **FR-API-009** | `GET /api/v1/jobs/:id/download` shall verify ownership and output expiration, then return a short-lived Cloudinary signed URL (TTL ≤ 15 minutes) and suggested output filename. | P0 | Expired jobs return `410 Gone`; valid requests return a single-purpose signed URL that fails after expiration. |
| **FR-API-010** | A scheduled background cleanup job shall delete expired Cloudinary input/output assets and mark/purge expired DB records after the 24-hour retention period. | P0 | Assets older than 24h are deleted from Cloudinary and marked `is_expired = true` within 1 hour of expiration. |

### 2.3 Python Processing Engine (`FR-PROC`)

| ID | Requirement | Priority | Acceptance Criteria |
| :--- | :--- | :--- | :--- |
| **FR-PROC-001** | Python workers shall consume conversion jobs from Redis using the official `bullmq` Python SDK matching NestJS queue names and JSON payload schemas. | P0 | Job enqueued by NestJS `@nestjs/bullmq` is picked up and processed end-to-end by Python worker. |
| **FR-PROC-002** | Workers shall re-validate downloaded input files (magic bytes, ZIP/PDF structural integrity, page count, non-corrupted header) inside an isolated temporary job directory before running conversion. | P0 | Spoofed extensions (e.g., `.exe` renamed to `.pdf`) or zip bombs are rejected immediately with `INVALID_FILE_FORMAT`. |
| **FR-PROC-003** | Workers shall implement all 14 specified tools accurately with tool-specific parameter handling (page ranges, DPI, compression level, image order, passwords, optional OCR). | P0 | All 14 tools pass automated fixture tests verifying output readability, format validity, and option application. |
| **FR-PROC-004** | Workers shall execute LibreOffice headless conversions using isolated temporary `UserInstallation` profiles or dedicated `unoserver` instances to prevent `.lock` collisions. | P0 | 4+ concurrent Word/PPT/Excel-to-PDF jobs succeed without lock errors or 0-byte outputs. |
| **FR-PROC-005** | For `Protect PDF`, user/owner passwords shall be passed in memory via secure job payload (or ephemeral encrypted field) and MUST NEVER be written to application logs, filenames, error traces, or DB columns. | P0 | Log audit confirms zero plaintext password appearances even when `Protect PDF` fails. |
| **FR-PROC-006** | Workers shall clean up their temporary local working directory (`/tmp/jobs/<jobId>`) in a `finally` block regardless of success, failure, or timeout. | P0 | Temporary disk usage returns to baseline after every job completes or errors. |
| **FR-PROC-007** | Workers shall validate the generated output file (non-zero size, valid magic bytes/structure, non-corrupted open check) prior to uploading the result to Cloudinary. | P0 | Empty or corrupted output files trigger an explicit conversion failure rather than delivering broken files. |

### 2.4 Real-Time Communication (`FR-RT`)

| ID | Requirement | Priority | Acceptance Criteria |
| :--- | :--- | :--- | :--- |
| **FR-RT-001** | NestJS shall run a Socket.IO WebSocket Gateway allowing authenticated anonymous devices to join device/job rooms (`device:<deviceId>`, `job:<jobId>`). | P0 | Device connects with valid HMAC handshake and receives events scoped strictly to its own `device_id`. |
| **FR-RT-002** | Workers shall emit genuine stage transitions (`preparing`, `processing`, `converting`, `compressing`, `finalizing`, `uploading_result`) via Redis Pub/Sub to the NestJS Gateway. | P0 | Client receives stage updates within < 500 ms of worker transition. |
| **FR-RT-003** | When WebSocket connection drops or app resumes from background, the mobile client shall automatically reconnect and immediately reconcile state via `GET /api/v1/jobs/:id`. | P0 | Switching app to background for 30s and returning restores accurate current stage or final result without missing completion. |

---

## 3. Non-Functional Requirements

### 3.1 Security (`NFR-SEC`)

| ID | Requirement | Target / Verification |
| :--- | :--- | :--- |
| **NFR-SEC-001** | All mobile-to-backend, backend-to-Cloudinary, backend-to-Supabase, and backend-to-Redis network traffic shall use TLS 1.2+ (HTTPS / WSS / TLS Redis). | Verified via network config & SSL test; plaintext HTTP rejected in production. |
| **NFR-SEC-002** | Uploaded documents shall be stored in Cloudinary with `resource_type: "raw"` and `type: "authenticated"` (or `private`), never as publicly listable/indexable URLs. | Direct unauthenticated GET to raw Cloudinary asset URL returns HTTP 401/403/404. |
| **NFR-SEC-003** | Signed download URLs shall expire within ≤ 15 minutes (900 seconds) of issuance. | URL requested after 15m fails with authorization error from Cloudinary. |
| **NFR-SEC-004** | API endpoints shall enforce tiered rate limiting (e.g., max 15 job creations/minute and 60/hour per `device_id`/IP). | Exceeding threshold returns `429 Too Many Requests` with `Retry-After` header. |
| **NFR-SEC-005** | Python processing containers shall run as non-root users with read-only root filesystem (except `/tmp`), dropped Linux capabilities, and disabled outbound network access except to Cloudinary/Redis (or NestJS-proxied fetch). | Container security scan (`docker inspect` / `trivy`) verifies non-root UID and capability drop. |
| **NFR-SEC-006** | PDF and Office parsers shall disable external entity resolution (XXE), remote image/link fetching during LibreOffice/HTML/XML parsing, and macro execution. | Security test fixtures containing XXE payloads or macro scripts do not execute or exfiltrate host files. |
| **NFR-SEC-007** | Passwords for `Protect PDF` and PII/filenames in error logs shall be redacted via structured logger scrubbing rules. | Automated log assertion test verifies password field is replaced with `[REDACTED]`. |

### 3.2 Performance (`NFR-PERF`) — Targets vs. Benchmarks

> **Important Distinction:** All values below are **Engineering Targets** to guide architecture and sizing. **Verified Benchmarks** do not exist yet and must be measured in Phase 9 before SLA claims are published.

| ID | Metric | Engineering Target | Notes / Conditions |
| :--- | :--- | :--- | :--- |
| **NFR-PERF-001** | Mobile cold startup to interactive screen | ≤ 2.0 seconds (mid-range device) | Measured on iPhone 13 / Pixel 6a class hardware in release build. |
| **NFR-PERF-002** | API metadata / status response time (p95) | ≤ 250 ms | Excludes file upload transfer time. |
| **NFR-PERF-003** | WebSocket event propagation (worker → mobile) | ≤ 500 ms | Under normal network conditions. |
| **NFR-PERF-004** | Processing time — Simple PDF utility (Split/Merge/Protect, < 10 MB, ≤ 50 pages) | Target ≤ 5 seconds | Benchmark pending Phase 9. |
| **NFR-PERF-005** | Processing time — Office to PDF (LibreOffice warm `unoserver`, < 10 MB) | Target ≤ 12 seconds | Cold LibreOffice startup adds ~2–4s if not pooled. |
| **NFR-PERF-006** | Processing time — Complex PDF to Word/Excel with OCR (10 pages) | Target ≤ 30–60 seconds | CPU-bound; scales with page count and OCR density. |
| **NFR-PERF-007** | Worker per-job memory ceiling | ≤ 1.5 GB RAM per worker slot | Enforced via container memory limits and `ulimit`/subprocess caps. |
| **NFR-PERF-008** | Hard per-job execution timeout | 180 seconds (3 minutes) | Jobs exceeding 180s are terminated cleanly and marked `failed` (`PROCESSING_TIMEOUT`). |
| **NFR-PERF-009** | Maximum input file size (v1.0 baseline) | 10 MB (Cloudinary Free) / 20–40 MB (Cloudinary Plus/Advanced) — *Pending plan confirmation* | Configurable via environment variable `MAX_FILE_SIZE_BYTES`. |
| **NFR-PERF-010** | Maximum PDF page count per job | 200 pages (standard tools); 30 pages (OCR-enabled PDF→Word/Excel) | Prevents worker OOM/CPU starvation from 2,000-page files. |

### 3.3 Reliability, Availability & Scalability (`NFR-REL`)

| ID | Requirement | Target / Verification |
| :--- | :--- | :--- |
| **NFR-REL-001** | Transient infrastructure errors (Redis hiccup, Cloudinary 5xx) shall retry automatically up to 2 times with exponential backoff (2s, 8s); deterministic input errors (`CORRUPT_FILE`, `ENCRYPTED_INPUT`) shall fail immediately without retry. | Unit/integration tests confirm retry vs. non-retry classification. |
| **NFR-REL-002** | Jobs failing permanently after retries shall move to a BullMQ Dead-Letter state / retention log for operator inspection without leaking user document content. | Failed job record retains sanitized error code + tool ID. |
| **NFR-REL-003** | Worker pool shall scale horizontally by adding container replicas listening to the same Redis queues without code changes. | Load test scaling from 1 to 3 worker replicas increases throughput linearly for independent jobs. |
| **NFR-REL-004** | Target production service availability (post-launch operational target). | ≥ 99.5% monthly uptime (requires paid non-pausing Supabase & Redis tiers). |

### 3.4 Accessibility & Usability (`NFR-ACC`)

| ID | Requirement | Target / Verification |
| :--- | :--- | :--- |
| **NFR-ACC-001** | All text and interactive elements in Light and Dark themes shall meet WCAG 2.1 AA contrast ratios (≥ 4.5:1 normal text, ≥ 3:1 large text/icons). | Verified via contrast matrix in [03-UI-UX-DESIGN-SYSTEM.md](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/docs/03-UI-UX-DESIGN-SYSTEM.md). |
| **NFR-ACC-002** | All interactive tap targets shall measure at least 44×44 pt (iOS) / 48×48 dp (Android). | Verified via component audit and UI inspection. |
| **NFR-ACC-003** | Screen readers (VoiceOver / TalkBack) shall announce tool names, file selection status, current processing stage, and download/share actions via `accessibilityLabel` and `accessibilityLiveRegion`. | Verified via manual VoiceOver & TalkBack test pass. |
| **NFR-ACC-004** | Dynamic font scaling up to 135% (OS accessibility text size) shall wrap cleanly without clipped buttons or overlapping cards. | Tested on iOS Large Text and Android Font Scale 1.3x. |

---

## 4. System Interface & Environment Requirements

- **Mobile OS Support:** iOS 15.0+ and Android 8.0 (API 26)+.
- **Runtime Environments:**
  - Mobile: Expo SDK 58 (React Native 0.88.1, React 19.3.0, TypeScript 5.x).
  - Backend: Node.js 22.x LTS, NestJS v12.
  - Processing Worker: Python 3.11+ / 3.12+, LibreOffice (latest stable headless), QPDF (for `pikepdf`), ONNX Runtime (for `RapidOCR`).
  - Data & Queue: Supabase PostgreSQL 15+, Redis 7.x.
  - Object Storage: Cloudinary (`raw` authenticated delivery, PDF delivery restriction disabled).

---

## 5. Traceability Summary

- UI & Screen Specifications → [03-UI-UX-DESIGN-SYSTEM.md](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/docs/03-UI-UX-DESIGN-SYSTEM.md)
- Mobile Requirements (`FR-MOB-*`) → [04-MOBILE-APPLICATION-ARCHITECTURE.md](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/docs/04-MOBILE-APPLICATION-ARCHITECTURE.md)
- Backend & Queue Requirements (`FR-API-*`, `FR-RT-*`) → [05-BACKEND-AND-SYSTEM-ARCHITECTURE.md](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/docs/05-BACKEND-AND-SYSTEM-ARCHITECTURE.md) & [08-API-AND-REALTIME-SPECIFICATION.md](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/docs/08-API-AND-REALTIME-SPECIFICATION.md)
- Data & Storage (`FR-API-009`, `FR-API-010`) → [06-DATABASE-AND-STORAGE-DESIGN.md](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/docs/06-DATABASE-AND-STORAGE-DESIGN.md)
- Conversion Tools (`FR-PROC-*`) → [07-FILE-CONVERSION-ENGINE.md](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/docs/07-FILE-CONVERSION-ENGINE.md)
- Security & DevOps (`NFR-SEC-*`, `NFR-REL-*`) → [09-SECURITY-PRIVACY-AND-DEVOPS.md](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/docs/09-SECURITY-PRIVACY-AND-DEVOPS.md)
