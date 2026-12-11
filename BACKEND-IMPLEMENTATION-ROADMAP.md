# Convera — Backend Implementation Roadmap

**Workspace:** `D:\Convera-backend`  
**Architecture Reference:** Approved Master Documentation (`01`–`10`, `ADR-001`–`ADR-010`)  
**Last Updated:** 2026-12-06  

---

## 1. Target Workspace Structure

Following inspection of `D:\Convera-backend` (empty) and `D:\Convera\convera-app` (Expo SDK 58 starter), the proposed layout in the backend master instructions is **correct and cleanly separates concerns**:

```text
D:\Convera-backend\
├── nest-backend\                     # Application 1: NestJS v12 API, Orchestration, Auth, WS, Cleanup
│   ├── src\
│   ├── test\
│   ├── .env.example
│   ├── Dockerfile
│   └── package.json
├── python-engine\                    # Application 2: Independent Python Document Conversion Engine
│   ├── convera_engine\
│   │   ├── core\                     # Config, BullMQ consumer, Redis event publisher, temp sandbox
│   │   ├── security\                 # Magic-byte validation, zip-bomb guard, output verifier
│   │   ├── storage\                  # Signed URL download / private upload helper
│   │   ├── libreoffice\              # Isolated UserInstallation / unoserver pool client
│   │   └── converters\               # 14 modular tool processors (registry-dispatched)
│   ├── tests\                        # pytest unit, fixture, and adversarial security tests
│   ├── .env.example
│   ├── Dockerfile
│   └── pyproject.toml
├── infrastructure\                   # Docker Compose (dev Redis + unoserver + worker), local DB/infra scripts
├── docs\                             # Synchronized Convera backend/product/architecture documentation
├── scripts\                          # Dev utility scripts (smoke checks, fixture generators)
├── .gitignore
├── README.md
├── PROJECT-IMPLEMENTATION-STATUS.md
└── BACKEND-IMPLEMENTATION-ROADMAP.md
```

### Coupling & Boundary Rule
- `nest-backend/` and `python-engine/` share **zero source code imports**.
- They communicate strictly over documented contracts:
  1. **Redis BullMQ Queues:** `convert:fast`, `convert:office`, `convert:heavy` (NestJS `@nestjs/bullmq` producer ↔ Python `bullmq` worker).
  2. **Redis Pub/Sub Channel:** `convera:job-events` (Python emits genuine stage/completion/failure JSON → NestJS persists to Supabase PostgreSQL & relays via Socket.IO).
  3. **Cloudinary Private Raw Storage:** NestJS validates uploads & issues short-lived signed URLs; Python fetches inputs and uploads verified outputs.

---

## 2. Dependency-Aware Backend Implementation Phases

```mermaid
flowchart TD
    P0["Phase 0: Audit & Plan (DONE)"] --> P1["Phase 1: Workspace Scaffold, Docs Sync & Local Redis (DONE)"]
    P1 --> P2["Phase 2: NestJS Core, Config, Device HMAC & Rate Limit (DONE)"]
    P2 --> P3["Phase 3: Supabase PG Schema, Uploads & Cloudinary Storage (DONE)"]
    P1 --> P4["Phase 4: Python Engine Core, Sandbox & BullMQ Runner (DONE)"]
    P3 --> P5["Phase 5: Job Orchestration, AES-GCM & Socket.IO Gateway (DONE)"]
    P4 --> P5
    P5 --> P6["Phase 6: Wave 1 Tools (7 Tools: PDF Mgmt, Images, Word->PDF) (DONE)"]
    P6 --> P7["Phase 7: Wave 2 Tools (7 Tools: Office, PDF->Word/Excel/PPT + OCR) (DONE)"]
    P7 --> P8["Phase 8: E2E Integration, Benchmarks & Security Audit (DONE)"]
```

---

### Phase 1 — Workspace Scaffolding, Infrastructure & Documentation Sync *(Recommended First Implementation Phase)*
- **Dependencies:** Phase 0 approval + confirmation on brand naming (`Convera`), licensing choice, and starting Docker Desktop.
- **Scope:**
  - Initialize Git, root `.gitignore`, root `README.md`.
  - Copy and align the 15-file master documentation into `D:\Convera-backend\docs\`.
  - Initialize clean `nest-backend/` (`npx @nestjs/cli new` with TypeScript strict mode) and `python-engine/` package layout (`pyproject.toml`, `.env.example`, no conversion tools yet).
  - Create `infrastructure/docker-compose.yml` for local Redis 7.x + healthcheck.
- **Verification:** `nest-backend` builds & runs `/api/v1/health`; Redis container accepts `PING`; `python-engine` skeleton imports & passes smoke pytest.

### Phase 2 — NestJS Core Foundation, Device Identity & Rate Limiting
- **Dependencies:** Phase 1.
- **Scope:**
  - Zod environment validation (`env.validation.ts`), global exception filter, Pino structured logging with strict secret/password redaction, Helmet, CORS, and Swagger (`/api/docs`).
  - `ToolsModule` (`GET /api/v1/tools` canonical 14-tool registry & limits).
  - `DevicesModule` (`POST /api/v1/devices/register`) & `DeviceHmacGuard` (`X-Device-Id`, `X-Device-Timestamp`, `X-Device-Signature`).
  - Redis-backed `@nestjs/throttler` rate limiting.
- **Verification:** Jest + Supertest integration tests verifying valid/expired/invalid HMAC signatures, clock-skew bounds, password redaction in logs, and `429` throttling.

### Phase 3 — Supabase PostgreSQL, Upload Validation & Cloudinary Private Storage
- **Dependencies:** Phase 2 + Supabase & Cloudinary environment credentials.
- **Scope:**
  - Database client configured for Supavisor Transaction Mode (`port 6543`) + SQL migration scripts (`port 5432`) for `devices`, `file_assets`, `conversion_jobs`, `job_input_files`, `job_stage_events`.
  - `UploadsModule` (`POST /api/v1/uploads`) with streaming size limit, extension/MIME check, and magic-byte validation (`%PDF-`, OOXML ZIP, OLE2, JPEG/PNG/WebP/HEIF).
  - `StorageModule` wrapping Cloudinary (`resource_type: 'raw'`, `type: 'authenticated'`, UUID `public_id`s, short-lived signed URLs).
  - `CleanupModule` 15-minute cron deleting expired (>24h) assets.
- **Verification:** Integration tests proving spoofed extensions fail `400`, unsigned Cloudinary URLs return `401/403`, signed URLs download cleanly, and expired test assets purge.

### Phase 4 — Python Processing Engine Core, Sandbox & Polyglot BullMQ Worker
- **Dependencies:** Phase 1 (can run in parallel with Phases 2–3 once Phase 1 is complete).
- **Scope:**
  - Dockerized `python-engine` image (`python:3.11-slim-bookworm`, LibreOffice + `unoserver`, open fonts `Liberation`/`Carlito`/`Caladea`, `libgomp1`, pre-cached `RapidOCR` weights, non-root user).
  - Official `bullmq` Python worker consuming `convert:fast`, `convert:office`, `convert:heavy` queues.
  - Per-job isolated `/tmp/convera-jobs/<jobId>` sandbox (`finally` cleanup), Redis stage event publisher, cancellation check, input security validators (magic bytes, ZIP-bomb ratio guard, encrypted input guard), and output integrity checks.
- **Verification:** `pytest` security & sandbox tests + concurrent `unoserver` stress test (4 parallel jobs without `.lock` errors or temp leaks).

### Phase 5 — Job Orchestration, Transient Secret Encryption & Socket.IO Real-Time Relay
- **Dependencies:** Phase 3 + Phase 4.
- **Scope:**
  - `JobsModule` (`POST /api/v1/jobs`, `GET /api/v1/jobs`, `GET /api/v1/jobs/:id`, `cancel`, `retry`, `download`, `DELETE /api/v1/jobs/:id`, `Idempotency-Key` in Redis, AES-256-GCM transient password encryption for `Protect PDF`).
  - `RealtimeModule` (`@WebSocketGateway({ namespace: '/jobs' })`) with HMAC handshake auth, Redis adapter, and Redis Pub/Sub subscriber updating PostgreSQL and emitting `job:stage`, `job:completed`, `job:failed`, `job:cancelled`.
- **Verification:** End-to-end NestJS ↔ Redis ↔ Python ↔ Socket.IO integration test using a deterministic test job verifying real-time stage delivery, cancellation, and zero DB password persistence.

### Phase 6 — Wave 1 Conversion Tools (7 Core Tools)
- **Dependencies:** Phase 5.
- **Tools:**
  1. `split-pdf` (`pikepdf`)
  2. `merge-pdf` (`pikepdf`)
  3. `protect-pdf` (`pikepdf` AES-256 `R=6`)
  4. `compress-pdf` (`pikepdf` + `Pillow` image downsampling presets + size regression guard)
  5. `image-to-pdf` (`img2pdf` + `Pillow` EXIF + `pillow-heif`)
  6. `pdf-to-image` (`pypdfium2` + `Pillow` + `.zip` multi-page packaging)
  7. `word-to-pdf` (isolated LibreOffice `unoserver` + metric open fonts)
- **Verification:** Comprehensive `pytest` golden + adversarial fixture tests per tool, plus API-to-worker E2E tests for all 7 tools.

### Phase 7 — Wave 2 Conversion Tools (7 Remaining Tools)
- **Dependencies:** Phase 6.
- **Tools:**
  1. `ppt-to-pdf` (LibreOffice `unoserver`)
  2. `excel-to-pdf` (`openpyxl` / `pandas` print-fit prep + LibreOffice `unoserver`)
  3. `word-to-ppt` (`python-docx` + `python-pptx`)
  4. `ppt-to-word` (`python-pptx` + `python-docx`)
  5. `pdf-to-ppt` (`pdfplumber` + `pypdfium2` + `python-pptx`)
  6. `pdf-to-word` (`pdfplumber` + `pypdfium2` + `RapidOCR` + `python-docx`)
  7. `pdf-to-excel` (`pdfplumber` + `pypdfium2` + `RapidOCR` + `openpyxl` + `pandas`)
- **Verification:** Golden digital + scanned OCR fixture tests, `<= 1.5 GB` RSS memory validation, `180s` timeout enforcement, and `NO_TABLES_DETECTED` handling.

### Phase 8 — End-to-End Integration, Load Benchmarking & Security Hardening
- **Dependencies:** Phase 7.
- **Scope:**
  - Verify live integration compatibility with `D:\Convera\convera-app` API contracts.
  - Benchmark p50/p95 processing latency & memory across small/medium/large fixtures for all 14 tools.
  - Execute full security audit (IDOR, malicious files, log password scrub, container `trivy` scan) and CI/CD pipelines.
- **Verification:** 100% pass on Production Readiness Checklist in `docs/10-TESTING-AND-IMPLEMENTATION-ROADMAP.md`.
