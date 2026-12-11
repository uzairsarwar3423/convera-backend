# 10 — Testing & Implementation Roadmap

**Product Name:** The Converted  
**Document Version:** 1.0.0  
**Status:** Draft for Review  
**Last Updated:** 2026-12-06  

---

## 1. Comprehensive Testing Strategy

### 1.1 Testing Pyramid by Layer

| Layer | Tools | Scope & Coverage Expectations |
| :--- | :--- | :--- |
| **Mobile Unit & Component** | Jest + React Native Testing Library (`@testing-library/react-native`) | Tool registry schemas, Zod option validators, HMAC request signer, Zustand store, UI components (`Button`, `ToolCard`, `StageStepper`). |
| **Mobile UI & E2E** | Maestro (recommended for Expo) or Detox | First-launch Welcome → Home flow, Search filtering, Tool Detail 8-step flow, Theme toggle, Cache clearing, Offline/Reconnection banner. |
| **NestJS API Unit & Integration** | Jest + Supertest + Testcontainers (Redis / Postgres) | Device registration, HMAC verification & replay rejection, magic-byte validation, BullMQ job enqueueing, idempotency, rate limiting, cleanup cron. |
| **Python Conversion Engine** | `pytest` + Golden Fixture Corpus | Every single one of the 14 tools tested against clean, complex, edge-case, and adversarial fixtures (valid outputs opened & asserted programmatically). |
| **WebSocket & Concurrency** | Socket.IO test client + `k6` / Locust | Stage sequence integrity, multi-client room isolation, simultaneous LibreOffice conversions without `.lock` errors, reconnection sync. |

### 1.2 Conversion Quality & Adversarial Test Suite
Maintain a versioned `fixtures/` test corpus containing:
- **Valid Inputs:** Digital PDFs (single/multi-column, tables, images), scanned PDFs (for OCR), `.docx`/`.doc`, `.pptx`/`.ppt`, `.xlsx`/`.xls`/`.csv`, JPEG/PNG/WebP/HEIC (with EXIF orientation tags 1–8).
- **Edge Cases:** 1-page & 200-page PDFs, already-compressed PDFs, wide 20-column Excel sheets, empty cells, Unicode/RTL/accented characters.
- **Security & Malicious Fixtures:** `.exe` renamed to `.pdf`, ZIP bomb `.docx`, XXE XML payload inside `.docx`, password-encrypted PDFs (for non-Protect tools), out-of-bounds Split PDF page ranges (`999`, `5-2`, `-1`).

### 1.3 Large-File, Network Failure & Device Testing
- **Large Files:** Test at 95% of configured ceiling (e.g., `9.5 MB` on Free tier, `38 MB` on Advanced) monitoring peak Python worker RSS memory (`<= 1.5 GB`).
- **Network Failure:** Toggle Airplane Mode mid-upload (verifies retry/clean error), background app during `converting` for 45s (verifies `AppState` resync + polling fallback).
- **Physical Device Matrix:** Minimum test coverage on iOS (small screen iPhone SE / standard iPhone 15 + iOS 15/18) and Android (mid-range API 26–34 Samsung/Pixel, testing SAF document picker & Share Sheet).

---

## 2. Production Release Readiness Checklist

- [ ] All 14 tools pass automated `pytest` fixture & security validation suites.
- [ ] Zero plaintext passwords (`Protect PDF`) appear anywhere in NestJS logs, Python logs, Redis payloads, or DB rows.
- [ ] Cloudinary "Restrict PDF and ZIP files delivery" setting verified disabled, and all assets confirmed `type: authenticated` (unauthenticated GET returns 401/403).
- [ ] 24-hour cleanup cron verified deleting both input and output Cloudinary assets.
- [ ] Supabase running on non-pausing production tier (Pro+) with Supavisor port `6543` active.
- [ ] Legal pages live at canonical domain (`Privacy Policy`, `Terms of Service`, `Support`).
- [ ] VoiceOver (iOS) and TalkBack (Android) audit passed across all primary screens.
- [ ] `npx expo-doctor` reports zero compatibility warnings; iOS & Android EAS release builds verified on physical devices.
- [ ] Performance benchmarks recorded for all 14 tools and published internally.

---

## 3. Dependency-Aware Implementation Roadmap

> **Note:** Phases represent logical execution milestones without invented calendar deadlines.

```mermaid
flowchart LR
    P1["Phase 1: Init & Design Foundation"] --> P2["Phase 2: Mobile UI Shell"]
    P1 --> P3["Phase 3: NestJS Backend Foundation"]
    P3 --> P4["Phase 4: Supabase & Cloudinary"]
    P3 --> P5["Phase 5: Python Engine Core"]
    P4 --> P6["Phase 6: BullMQ & WebSockets"]
    P5 --> P6
    P6 --> P7["Phase 7: First Wave Tools (PDF Mgmt + Images)"]
    P7 --> P8["Phase 8: Remaining Tools (Office + OCR/Tables)"]
    P2 --> P9["Phase 9: End-to-End Integration & Optimization"]
    P8 --> P9
    P9 --> P10["Phase 10: QA, Security Audit & Release"]
```

### Phase 1: Project Initialization & Design Foundation
- **Objectives:** Establish monorepo/multi-package repository structure, shared contracts, design tokens, and local Docker dev environment.
- **Tasks:** Initialize Expo SDK 58 app, NestJS v12 app, Python worker package, Docker Compose (Redis + worker), configure TypeScript strictness, linting, CI workflows, and Design System tokens (`tokens.ts`).
- **Dependencies:** Approved documentation package + resolution of open domain/Cloudinary plan questions.
- **Deliverables:** Compiling skeleton apps, design token package, `docker-compose.yml`.
- **Completion Criteria:** `expo-doctor`, `nest build`, and `pytest` smoke tests pass in CI.
- **Risks:** Expo native dependency mismatches if packages aren't installed via `npx expo install`.

### Phase 2: Mobile UI Implementation (Static / Mocked)
- **Objectives:** Build the complete grayscale + single-accent minimalist UI across all screens with mocked data.
- **Tasks:** Implement ThemeProvider (Light/Dark/System), Welcome Screen, 4-tab layout (`Home`, `Tools`, `History`, `Settings`), Home search/featured/categories, uniform 8-step Tool Detail screen, and specialized workflows (Merge reorder, Split range, Compress presets, Protect password form).
- **Dependencies:** Phase 1.
- **Deliverables:** Interactive navigable mobile app with full component library.
- **Completion Criteria:** All screens match `03-UI-UX-DESIGN-SYSTEM.md` in Light & Dark modes with WCAG AA contrast verified.
- **Risks:** Drag-to-reorder performance on Android if not built with `Reanimated` + `Gesture Handler`.

### Phase 3: NestJS Backend Foundation
- **Objectives:** Stand up NestJS core modules, Swagger, device HMAC authentication, rate limiting, and upload validation.
- **Tasks:** Implement `DevicesModule`, `DeviceHmacGuard`, `ToolsModule` (14-tool registry), `UploadsModule` (magic-byte + size validator), structured logger with redaction, and global exception filter.
- **Dependencies:** Phase 1.
- **Deliverables:** Running NestJS API with Swagger docs and unit tests.
- **Completion Criteria:** Invalid signatures, spoofed MIME types, and rate-limit bursts are rejected cleanly.
- **Risks:** Timestamp drift on mobile devices causing false `401` errors (mitigate with `Date` header hint or 5-minute window).

### Phase 4: Supabase & Cloudinary Integration
- **Objectives:** Wire persistent metadata storage and private raw object storage with lifecycle cleanup.
- **Tasks:** Author PostgreSQL migrations, configure Supavisor connection, implement `StorageService` (Cloudinary `raw` + `authenticated` upload, signed download URLs, delete API), and build 15-minute `CleanupService` cron.
- **Dependencies:** Phase 3 + Cloudinary account configuration verified.
- **Deliverables:** Working persistence + private upload/download + retention purge.
- **Completion Criteria:** Uploaded PDFs are inaccessible via unsigned URLs and purge cleanly after expiration.
- **Risks:** Cloudinary "Restrict PDF and ZIP delivery" blocking signed downloads if not disabled in Console.

### Phase 5: Python Processing Engine Core
- **Objectives:** Build worker harness, security sandboxing, `unoserver` isolation, and validation utilities.
- **Tasks:** Implement `bullmq` Python worker runner, temp sandbox lifecycle (`/tmp/jobs/<id>`), Redis stage event publisher, LibreOffice `unoserver` container/pool, and input/output integrity validators.
- **Dependencies:** Phase 1.
- **Deliverables:** Dockerized Python worker base capable of executing dummy jobs safely.
- **Completion Criteria:** Temp files always clean up on crash/timeout; 4 concurrent LibreOffice test runs succeed without lock errors.
- **Risks:** Licensing audit (confirm Artifex vs permissive stack decision before adding libraries).

### Phase 6: Background Jobs & Real-Time Communication
- **Objectives:** Connect NestJS, Redis/BullMQ, Python workers, and Socket.IO WebSockets end-to-end.
- **Tasks:** Wire `JobsModule` (`POST /jobs`, `cancel`, `retry`, `download`), `EventsGateway` with Redis Pub/Sub adapter, AES-256-GCM transient payload encryption for `Protect PDF`, and mobile `useJobProgress` (Socket.IO + polling fallback).
- **Dependencies:** Phase 3, Phase 4, Phase 5.
- **Deliverables:** Live real-time stage updates from Python worker to mobile UI.
- **Completion Criteria:** Reconnecting or backgrounding app recovers accurate job status without dropped completions.
- **Risks:** Socket.IO sticky-session issues when scaling NestJS (mitigated via Redis adapter + WebSocket-only transport).

### Phase 7: Implement First Wave Conversion Tools (7 Tools)
- **Objectives:** Implement deterministic, fast PDF & Image tools (`Split PDF`, `Merge PDF`, `Compress PDF`, `Protect PDF`, `Image to PDF`, `PDF to Image`, `Word to PDF`).
- **Tasks:** Build pipelines using `pikepdf`, `img2pdf`, `Pillow`, `pypdfium2`, and `unoserver`; wire per-tool mobile options and `pytest` fixture suites.
- **Dependencies:** Phase 6.
- **Deliverables:** 7 production-ready tools with full test coverage.
- **Completion Criteria:** All 7 tools pass golden + adversarial fixtures and mobile E2E runs.
- **Risks:** HEIC image orientation or PNG alpha edge cases in `Image to PDF`.

### Phase 8: Implement Remaining Conversion Tools (7 Tools)
- **Objectives:** Implement Office & layout-reconstruction/OCR tools (`PowerPoint to PDF`, `Excel to PDF`, `Word to PowerPoint`, `PowerPoint to Word`, `PDF to Word`, `PDF to PowerPoint`, `PDF to Excel`).
- **Tasks:** Build LibreOffice presentation/spreadsheet pipelines, `python-docx`/`python-pptx` structural converters, and `pdfplumber` + `RapidOCR` + `openpyxl` table/document extractors.
- **Dependencies:** Phase 7.
- **Deliverables:** All 14 v1.0 tools complete and tested.
- **Completion Criteria:** All 14 tools pass quality thresholds, memory caps (`<= 1.5 GB`), and timeout bounds.
- **Risks:** Memory spikes on multi-page OCR (`RapidOCR` + `pypdfium2`); mitigate via sequential page streaming and explicit `gc.collect()`.

### Phase 9: End-to-End Integration & Optimization
- **Objectives:** Connect mobile UI to live staging backend, optimize upload/download speeds, and run performance benchmarks.
- **Tasks:** Replace all mobile mocks, tune worker concurrency & font rendering, benchmark all 14 tools across small/medium/large fixtures, refine error UX and empty/retry states.
- **Dependencies:** Phase 2, Phase 8.
- **Deliverables:** Feature-complete staging build + recorded benchmark report.
- **Completion Criteria:** Targets in `02-SOFTWARE-REQUIREMENTS-SPECIFICATION.md` verified or updated with observed benchmarks.
- **Risks:** Mobile background upload interruption on slow cellular networks.

### Phase 10: QA, Security Audit & Production Readiness
- **Objectives:** Execute full security, accessibility, device matrix, and production deployment verification.
- **Tasks:** Run penetration/fuzz checks (malicious PDFs, ZIP bombs, IDOR, log redaction audit), VoiceOver/TalkBack audit, physical iOS/Android testing, production infra provisioning, and Release Checklist sign-off.
- **Dependencies:** Phase 9.
- **Deliverables:** Signed-off v1.0 Release Candidate ready for App Store / Google Play submission.
- **Completion Criteria:** 100% of Release Checklist items verified green.
- **Risks:** App Store / Play Store review delays if Privacy Policy or anonymous data handling disclosures are incomplete.
