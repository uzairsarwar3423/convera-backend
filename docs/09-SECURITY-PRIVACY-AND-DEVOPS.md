# 09 — Security, Privacy & DevOps

**Product Name:** The Converted  
**Document Version:** 1.0.0  
**Status:** Draft for Review  
**Last Updated:** 2026-12-06  

---

## 1. Threat Model & Security Controls

Users upload sensitive contracts, financial spreadsheets, IDs, and personal photos. Every uploaded document is treated as **untrusted binary input**, and every stored asset is treated as **confidential**.

| Threat Vector | Risk Level | Mitigation Control |
| :--- | :--- | :--- |
| **Spoofed Job Ownership / IDOR** | High | Every `jobId`/`fileId` query checks `device_id === verifiedHmacDeviceId`. UUIDs are never treated as bearer tokens alone. |
| **Public URL Leakage of Private Docs** | Critical | Cloudinary assets use `resource_type: "raw"` and `type: "authenticated"`. Download URLs expire in ≤ 15 minutes and use random UUID public IDs (no original filenames in paths). |
| **Malicious / Polyglot / Bomb Files** | High | Backend checks magic bytes + extension + max byte cap before storage; Python worker re-validates magic bytes, checks OOXML ZIP decompression ratio (`<= 100:1`, uncompressed `<= 250 MB`), and enforces page caps. |
| **XXE / SSRF / Macro Execution in Office/PDF** | High | `python-docx`/`openpyxl` read XML safely without external entities; LibreOffice runs in container with outbound network blocked (no internet access needed during conversion!) and macros disabled. |
| **Worker Host Compromise** | High | Python workers run as non-root UID (`10001`), read-only rootfs (except `/tmp` tmpfs), `--cap-drop=ALL`, strict RAM (`1.5 GB/slot`) and CPU/timeout caps. |
| **Password Leakage (`Protect PDF`)** | Critical | `userPassword`/`ownerPassword` are encrypted ephemerally in transit (TLS + optional AES-GCM job-key encryption in Redis), never written to PostgreSQL, filenames, or logs. Logger redacts `password`, `userPassword`, `ownerPassword`, `authorization`, `x-device-signature`. |
| **Abuse / Resource Exhaustion (Anonymous API)** | High | Multi-layer rate limiting (`@nestjs/throttler` backed by Redis) by IP + `device_id`, `devices.is_blocked` kill-switch, queue depth circuit breaker. |

---

## 2. Password & Ephemeral Secret Handling (`Protect PDF`)

1. Mobile app sends `userPassword` over **HTTPS (TLS 1.2+)** to `POST /api/v1/jobs`.
2. NestJS strips `userPassword`/`ownerPassword` before writing `sanitized_options` to PostgreSQL.
3. NestJS encrypts the transient password field with an application symmetric key (`JOB_PAYLOAD_ENCRYPTION_KEY`, AES-256-GCM) before placing it into the BullMQ Redis payload, ensuring plaintext passwords never sit idle in Redis memory or RDB/AOF snapshots.
4. Python worker decrypts in memory, passes to `pikepdf.Encryption(..., R=6)`, and drops the variable immediately.
5. On retry (`POST /api/v1/jobs/:id/retry`), `Protect PDF` prompts the user to re-enter the password on mobile because no server copy exists.

---

## 3. Data Privacy, Retention & Third-Party Implications

### Third-Party Processors
| Service | Data Processed | Privacy & Compliance Implications |
| :--- | :--- | :--- |
| **Supabase (PostgreSQL)** | Anonymous `device_id`, `secret_hash`, filenames, timestamps, job status | **Important:** Original filenames can contain PII (e.g., `John_Doe_Passport.pdf`). Document in Privacy Policy; purge job metadata after 30 days (or immediately on user Delete). |
| **Cloudinary** | Encrypted-at-rest binary input & output files | Stored privately (`authenticated`), auto-deleted within 24 hours. Select region matching user base (US/EU) where plan supports it. Verify Cloudinary DPA for commercial launch. |
| **Managed Redis** | Transient job IDs, tool options, stage events | Ephemeral keys only; TLS enabled; `Protect PDF` passwords encrypted with AES-256-GCM. |
| **Sentry (Optional Error Tracking)** | Sanitized stack traces, device OS/app version | Must configure `beforeSend` scrubber to strip filenames, headers, and IPs. |

### Privacy Policy & Terms Checklist (Required Before App Store / Play Store Review)
- Clear disclosure of anonymous `device_id` usage, 24-hour file retention, 30-day metadata history, and third-party infrastructure providers (Cloudinary, Supabase, hosting provider).
- Explicit "Delete History Item" action in mobile UI calling `DELETE /api/v1/jobs/:id` to satisfy user deletion expectations immediately.

---

## 4. Environment Variables Reference (No Real Secrets)

### NestJS Backend (`.env.example`)
```env
NODE_ENV=production
PORT=3000
API_PREFIX=api/v1
CORS_ORIGINS=https://theconverted.com

# Supabase PostgreSQL (Supavisor Transaction Pooler port 6543 for runtime; Direct 5432 for migrations)
DATABASE_URL=postgresql://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:6543/postgres?pgbouncer=true
DIRECT_DATABASE_URL=postgresql://postgres.<project-ref>:<password>@aws-0-<region>.supabase.com:5432/postgres

# Redis (TLS required in production)
REDIS_URL=rediss://default:<password>@<redis-host>:6380

# Cloudinary
CLOUDINARY_CLOUD_NAME=<cloud_name>
CLOUDINARY_API_KEY=<api_key>
CLOUDINARY_API_SECRET=<api_secret>
CLOUDINARY_ROOT_FOLDER=theconverted/prod

# Security & Limits
JOB_PAYLOAD_ENCRYPTION_KEY=<64_hex_chars_32_bytes>
SIGNED_DOWNLOAD_TTL_SECONDS=900
FILE_RETENTION_HOURS=24
MAX_FILE_SIZE_BYTES=10485760
```

### Python Worker (`.env.example`)
```env
ENV=production
REDIS_URL=rediss://default:<password>@<redis-host>:6380
CLOUDINARY_CLOUD_NAME=<cloud_name>
CLOUDINARY_API_KEY=<api_key>
CLOUDINARY_API_SECRET=<api_secret>
CLOUDINARY_ROOT_FOLDER=theconverted/prod
JOB_PAYLOAD_ENCRYPTION_KEY=<64_hex_chars_32_bytes>
WORKER_QUEUE_NAME=convert:fast
WORKER_CONCURRENCY=4
UNOSERVER_HOST=127.0.0.1
UNOSERVER_PORT=2003
TEMP_WORK_DIR=/tmp/theconverted-jobs
MAX_JOB_TIMEOUT_SECONDS=180
```

---

## 5. Containerization & Deployment Architecture

```mermaid
flowchart TB
    Internet["Mobile Clients (iOS / Android)"] --> LB["HTTPS / WSS Load Balancer (TLS Termination)"]
    LB --> API1["NestJS API Container #1"]
    LB --> API2["NestJS API Container #2"]

    API1 <--> Redis[("Managed Redis 7.x\nTLS + AOF Persistence")]
    API2 <--> Redis
    API1 --> Supa[("Supabase PostgreSQL\nSupavisor Pooler")]
    API2 --> Supa
    API1 --> Cloud[("Cloudinary Private Storage")]

    subgraph WorkerCluster["Auto-Scaled Worker Services"]
        WFast["Python Worker: convert:fast"]
        WOffice["Python Worker: convert:office + unoserver"]
        WHeavy["Python Worker: convert:heavy (OCR/Tables)"]
    end

    Redis <--> WFast
    Redis <--> WOffice
    Redis <--> WHeavy
    WFast --> Cloud
    WOffice --> Cloud
    WHeavy --> Cloud
```

### Deployment Platform Recommendations
- **Backend + Workers:** Containerized deployment on **Railway**, **Render**, **Fly.io**, or **AWS ECS Fargate** (supports Dockerized LibreOffice + Python + Redis private networking cleanly). *Note:* Serverless platforms (Vercel/AWS Lambda) are **NOT suitable** for NestJS WebSockets or LibreOffice/RapidOCR Python workers.
- **LibreOffice Sidecar / Multi-Process Pattern:** Inside `convert:office` containers, run `unoserver` daemon(s) managed by a lightweight supervisor (`supervisord` or Python process watcher) that restarts `soffice.bin` if memory exceeds 1.2 GB or a conversion hangs.

---

## 6. Observability, CI/CD & Rollback Strategy

### Structured Logging & Metrics
- **Format:** JSON logs (`pino` in NestJS, `structlog` in Python) correlated via `requestId` and `jobId`.
- **Key Metrics to Alert On:**
  - Queue depth > 50 jobs waiting for > 2 minutes.
  - Job failure rate > 5% over 10-minute window.
  - Cleanup job `failed_delete` count > 0 for > 2 hours.
  - Cloudinary storage utilization > 80% of plan quota.

### CI/CD Pipeline (GitHub Actions)
1. **PR Checks:** TypeScript typecheck (`tsc --noEmit`), ESLint, Prettier, Expo `expo-doctor`, NestJS unit tests, Python `pytest` conversion fixture tests, Docker build verification, `trivy` container vulnerability scan, `npm audit` / `pip-audit`.
2. **Staging Deploy:** Run DB migrations (`port 5432`) → deploy NestJS + Python workers → run E2E smoke tests across sample tools.
3. **Production Deploy & Rollback:** Blue/green or rolling container deploy with `/api/v1/health` readiness probe (`checks: postgres, redis`). On failure, roll back container image tag immediately; DB migrations must remain backward-compatible for 1 release window (`expand-contract` pattern).
