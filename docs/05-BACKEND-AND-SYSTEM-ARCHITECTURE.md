# 05 — Backend & System Architecture

**Product Name:** The Converted  
**Document Version:** 1.0.0  
**Status:** Draft for Review  
**Last Updated:** 2026-12-06  

---

## 1. End-to-End System Architecture

**The Converted** separates request orchestration, asynchronous job scheduling, and heavy document conversion into distinct, horizontally scalable layers:

1. **Mobile Client (React Native + Expo):** Handles file picking, client pre-validation, signed API requests, multipart upload, WebSocket + polling status tracking, local caching, and sharing.
2. **Backend API & Gateway (NestJS v12 + TypeScript):** Exposes REST `/api/v1/*` endpoints and Socket.IO WebSockets; handles anonymous device verification, rate limiting, file signature validation, Cloudinary private asset coordination, Supabase PostgreSQL persistence, and BullMQ job enqueueing.
3. **Message Broker & Real-Time Bus (Redis 7.x):** Hosts BullMQ job queues (shared via identical Lua scripts between NestJS and Python) and Redis Pub/Sub channels for genuine stage transitions + Socket.IO multi-instance adapter.
4. **Python Processing Workers (Python 3.11/3.12 + Official `bullmq` SDK):** Stateless containerized workers executing the 14 conversion pipelines inside isolated per-job temp directories with `unoserver`/isolated LibreOffice, `pikepdf`, `pypdfium2`, `pdfplumber`, `RapidOCR`, and `img2pdf`.
5. **Database (Supabase PostgreSQL):** Stores anonymous device registrations, job metadata, file asset references, stage audit history, and cleanup tracking.
6. **Object Storage (Cloudinary Private/Authenticated Raw Assets):** Stores encrypted-at-rest original input and converted output files behind signed, short-lived URLs with 24-hour automated lifecycle purging.

### System Architecture Diagram

```mermaid
flowchart LR
    subgraph Mobile["Mobile App (React Native + Expo)"]
        UI["UI / Expo Router"]
        FM["FileSystem & SecureStore"]
        WSClient["Socket.IO Client + Query"]
    end

    subgraph NestJS["NestJS API & Gateway (v12)"]
        AuthGuard["Device HMAC Guard + Throttler"]
        UploadCtrl["Uploads & Validation Module"]
        JobsCtrl["Jobs & Downloads Module"]
        Gateway["Socket.IO EventsGateway"]
        CleanupCron["Retention Cleanup Scheduler"]
    end

    subgraph Data["Managed Data & Storage"]
        Supabase[("Supabase PostgreSQL\n(Supavisor Pooler)")]
        Redis[("Redis 7.x\n(BullMQ + Pub/Sub)")]
        Cloudinary[("Cloudinary\n(raw / authenticated)")]
    end

    subgraph Workers["Python Worker Pool (Docker)"]
        BullPy["Official Python bullmq Worker"]
        Engine["14 Conversion Pipelines\n(pikepdf, pypdfium2, pdfplumber, RapidOCR, img2pdf)"]
        LO["Isolated LibreOffice / unoserver"]
    end

    UI --> AuthGuard
    FM -- "HTTPS Multipart Upload" --> UploadCtrl
    WSClient <--> |"WSS Socket.IO"| Gateway
    AuthGuard --> JobsCtrl
    UploadCtrl -- "Private Raw Upload" --> Cloudinary
    UploadCtrl --> Supabase
    JobsCtrl --> Supabase
    JobsCtrl -- "Enqueue Job" --> Redis
    JobsCtrl -- "Signed Download URL (TTL <= 15m)" --> FM
    Redis -- "Dequeue Job" --> BullPy
    BullPy -- "Download Input / Upload Result" --> Cloudinary
    BullPy --> Engine
    Engine --> LO
    BullPy -- "Publish Stage Events" --> Redis
    Redis -- "Subscribe Stage Events" --> Gateway
    Redis -- "Sync Status" --> JobsCtrl
    CleanupCron -- "Purge >24h Assets" --> Cloudinary
    CleanupCron -- "Mark Expired" --> Supabase
```

---

## 2. NestJS Backend Architecture

### Modular NestJS Structure
```text
backend/
├── src/
│   ├── main.ts                       # Bootstrap, Helmet, CORS, Swagger, ValidationPipe
│   ├── app.module.ts                 # Config, Throttler, BullMQ root, Schedule, Modules
│   ├── common/
│   │   ├── guards/
│   │   │   └── device-hmac.guard.ts  # Validates X-Device-Id, Timestamp, Signature
│   │   ├── filters/
│   │   │   └── http-exception.filter.ts # Uniform error envelope + password redaction
│   │   ├── interceptors/
│   │   │   └── logging.interceptor.ts # Structured JSON logging with field scrubbing
│   │   └── utils/
│   │       └── magic-bytes.util.ts   # Binary signature inspection
│   ├── modules/
│   │   ├── devices/                  # Anonymous device registration & revocation
│   │   ├── tools/                    # Canonical 14-tool registry & limits endpoint
│   │   ├── uploads/                  # Multipart streaming + validation + Cloudinary raw upload
│   │   ├── jobs/                     # Job creation, status, cancel, retry, history, download URL
│   │   ├── realtime/                 # Socket.IO Gateway + Redis Pub/Sub stage listener
│   │   ├── storage/                  # Cloudinary private/authenticated upload, sign, delete
│   │   ├── database/                 # Drizzle/Prisma Supabase client (Supavisor compatible)
│   │   └── cleanup/                  # Cron job purging >24h Cloudinary assets & expired jobs
│   └── config/
│       └── env.validation.ts         # Zod env validation at startup
├── test/
└── Dockerfile
```

### Core Responsibilities of NestJS
- **API Gateway & Validation:** Validates DTOs, enforces MIME/extension/magic-byte rules, checks tool-specific constraints (e.g., max 20 files for `Merge PDF`, valid page range syntax for `Split PDF`).
- **Sensitive Parameter Handling (Protect PDF):** For `Protect PDF`, NestJS receives the password over HTTPS, does **NOT** persist it to PostgreSQL, encrypts or passes it transiently in the BullMQ job payload over TLS Redis, and ensures logs/exceptions strip `password` fields. *(See [09-SECURITY-PRIVACY-AND-DEVOPS.md](file:///C:/Users/Hp/.gemini/antigravity/scratch/the-converted/docs/09-SECURITY-PRIVACY-AND-DEVOPS.md) for ephemeral field encryption.)*
- **Upload Coordination:** Uses backend-mediated streaming/temp-buffer upload (`POST /api/v1/uploads`) in v1.0 so NestJS inspects **exact file size and magic bytes** *before* storing anything in Cloudinary. This prevents malicious spoofed payloads from ever reaching Cloudinary or Python workers.

---

## 3. Python Processing Architecture & BullMQ Integration

### Polyglot BullMQ Strategy
Instead of building custom HTTP/gRPC glue or duplicating queues with Celery, NestJS (`@nestjs/bullmq`) and Python (`bullmq` official Python SDK) communicate **directly over Redis** using identical BullMQ Lua scripts and queue schemas.

#### Queue Topology (Separated by Workload Profile)
Separating fast CPU-light jobs from heavy LibreOffice/OCR jobs prevents a slow 30-page OCR PDF from blocking quick 1-second `Split PDF` or `Merge PDF` jobs:

| Queue Name | Tools Routed | Worker Pool Profile | Concurrency / Replica | Hard Timeout |
| :--- | :--- | :--- | :--- | :--- |
| `convert:fast` | `split-pdf`, `merge-pdf`, `protect-pdf`, `image-to-pdf`, `pdf-to-image`, `compress-pdf` | Lightweight Python (`pikepdf`, `pypdfium2`, `img2pdf`) | 4–6 concurrent async/process tasks | 90s |
| `convert:office` | `word-to-pdf`, `ppt-to-pdf`, `excel-to-pdf`, `word-to-ppt`, `ppt-to-word` | Python + isolated `unoserver` / LibreOffice headless | 2–3 concurrent tasks (1 LibreOffice profile per slot) | 150s |
| `convert:heavy` | `pdf-to-word`, `pdf-to-excel`, `pdf-to-ppt` | Python + `pdfplumber` + `RapidOCR` + `pypdfium2` | 2 concurrent tasks (memory-capped 1.5 GB/slot) | 180s |

### Job Lifecycle & State Machine

```mermaid
stateDiagram-v2
    [*] --> uploaded: File validated & in Cloudinary
    uploaded --> queued: NestJS adds BullMQ job
    queued --> preparing: Python worker acquires job & creates /tmp sandbox
    preparing --> processing: Input downloaded & re-verified
    processing --> converting: Format conversion running
    processing --> compressing: Compression pass running
    converting --> finalizing: Output integrity validation
    compressing --> finalizing: Output integrity validation
    finalizing --> uploading_result: Uploading output to Cloudinary
    uploading_result --> completed: DB updated + job:completed emitted
    queued --> cancelled: User cancels before execution
    preparing --> failed: Validation/download error
    converting --> failed: Conversion/timeout error
    uploading_result --> failed: Storage error (retried if transient)
    completed --> expired: 24h TTL cleanup deletes Cloudinary assets
```

### Worker Execution Mechanics
1. **Isolation Per Job:** Each job creates `/tmp/theconverted-jobs/<jobId>/` (`0700` permissions) and executes CPU-intensive/C-extension conversions in a bounded subprocess so memory leaks or C++ segfaults cannot poison the worker daemon.
2. **Real-Time Status Synchronization:**
   - Python worker publishes JSON stage updates to Redis channel `theconverted:job-events` AND updates job status in PostgreSQL (or NestJS subscribes to `theconverted:job-events` and updates both PostgreSQL + Socket.IO rooms atomically—**keeping DB writes centralized in NestJS!**).
   - **Recommended Pattern (Single DB Writer):** Python workers publish stage/completion/failure events to Redis Pub/Sub (plus BullMQ native `completed`/`failed` queue events via `QueueEvents` in NestJS). NestJS `QueueEvents` + Redis subscriber persists final state/metrics to Supabase PostgreSQL and broadcasts to Socket.IO clients. This avoids managing PostgreSQL connection pools inside Python workers!

### End-to-End Conversion Sequence

```mermaid
sequenceDiagram
    actor User
    participant Mobile as Mobile App
    participant API as NestJS API
    participant Cloud as Cloudinary (Private)
    participant DB as Supabase PG
    participant Redis as Redis (BullMQ)
    participant Py as Python Worker

    User->>Mobile: Pick file & tap "Convert Now"
    Mobile->>API: POST /api/v1/uploads (multipart + HMAC)
    API->>API: Validate magic bytes, MIME, size
    API->>Cloud: Upload raw authenticated asset
    Cloud-->>API: asset_id, bytes
    API->>DB: Insert file_assets row
    API-->>Mobile: 201 { fileId }

    Mobile->>API: POST /api/v1/jobs { toolId, fileIds, options }
    API->>DB: Insert conversion_jobs (status: queued)
    API->>Redis: Enqueue BullMQ job
    API-->>Mobile: 202 { jobId, status: queued }

    Mobile->>API: WSS Join room job:<jobId>
    Py->>Redis: Dequeue job
    Py->>Redis: Publish stage: "preparing"
    Redis-->>API: Stage event
    API-->>Mobile: WSS job:stage { stage: "preparing" }

    Py->>Cloud: Download private input via signed URL
    Py->>Py: Run conversion in /tmp/jobs/<jobId>
    Py->>Redis: Publish stage: "converting"
    API-->>Mobile: WSS job:stage { stage: "converting" }

    Py->>Py: Validate output file integrity
    Py->>Redis: Publish stage: "uploading_result"
    Py->>Cloud: Upload output raw authenticated asset
    Py->>Redis: Publish job:completed { outputAssetKey, outputBytes }

    API->>DB: Update conversion_jobs (status: completed)
    API-->>Mobile: WSS job:completed { jobId, outputFilename, outputBytes }

    Mobile->>API: GET /api/v1/jobs/:id/download
    API-->>Mobile: { downloadUrl (signed, 15m TTL) }
    Mobile->>Cloud: Download output file locally
```

---

## 4. Retry, Dead-Letter, Timeout & Duplicate Prevention

- **Transient vs. Permanent Errors:**
  - *Transient (Retried up to 2 times with exponential backoff: 2s, 8s):* `STORAGE_NETWORK_ERROR`, `REDIS_CONNECTION_LOST`, `UNOSERVER_RESTARTING`.
  - *Deterministic / Permanent (0 retries, fail immediately):* `INVALID_FILE_FORMAT`, `CORRUPT_INPUT`, `PASSWORD_PROTECTED_INPUT`, `PAGE_LIMIT_EXCEEDED`, `PROCESSING_TIMEOUT`.
- **Job Timeouts:** Enforced at two levels—Python `asyncio.wait_for` / subprocess timeout (90s–180s depending on queue) AND BullMQ `lockDuration` / stalled-job checker (stalled jobs re-evaluated after 60s).
- **Duplicate Prevention:** `POST /api/v1/jobs` supports `Idempotency-Key` stored in Redis (`SET NX EX 600`) mapping `(deviceId, idempotencyKey) -> jobId`.
- **Job Cancellation:**
  - If status is `queued`, NestJS calls `job.remove()` on BullMQ and marks DB `cancelled`.
  - If status is `preparing`/`processing`, NestJS sets a cancellation flag key `cancel:<jobId>` in Redis (`EX 300`); Python worker checks the flag between stages/pages and aborts cleanly before uploading output.
- **Dead-Letter Handling:** Failed jobs remain inspectable in BullMQ `failed` set (`removeOnFail: { age: 86400, count: 1000 }`) with sensitive options (`password`) scrubbed prior to enqueue/failure logging.

---

## 5. Anonymous User Architecture

- **No Accounts Required:** Every app installation generates a cryptographically random `device_id` (UUIDv4) and `device_secret` (256-bit) inside `expo-secure-store`.
- **Ownership Enforcement:** Every job and uploaded file row stores `device_id`. API routes verify the HMAC signature against `SHA-256(device_secret)` stored in `devices` table and enforce `row.device_id === request.deviceId`.
- **History Continuity & Limitations:**
  - Server history for a `device_id` persists for 30 days (metadata only), while actual Cloudinary input/output binaries expire after **24 hours**.
  - **Documented Limitation:** Because there is no cloud account, uninstalling the app on Android (or wiping Keychain) clears `device_secret`, severing access to previous server history. Local downloaded files remain in device storage only while the app/exports are retained by the user.

---

## 6. Scalability & Failure Recovery

- **NestJS API:** Stateless; scales horizontally behind any HTTPS/WSS load balancer using `@socket.io/redis-adapter` so WebSocket rooms work seamlessly across multiple NestJS instances.
- **Python Workers:** Stateless; scale horizontally per queue (`convert:fast`, `convert:office`, `convert:heavy`) based on queue depth (`bullmq` waiting count).
- **Failure Recovery:**
  - If a Python worker crashes mid-job (e.g., OOM kill), BullMQ marks the job stalled once lock expires and either retries (if attempts remain) or transitions to `failed` (`WORKER_CRASHED`), notifying the client cleanly.
  - Orphaned `/tmp` files inside crashed containers are isolated to ephemeral container storage and cleared on pod/container restart.
